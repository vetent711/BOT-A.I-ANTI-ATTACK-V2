/** VETENT JR private Google Drive backup bridge.
 * Deploy as Web App: Execute as Me. Store TOKEN and FOLDER_ID in Script Properties.
 * The Python bot encrypts snapshots before sending them; this script only stores ciphertext.
 */
function doPost(e) {
  try {
    const body = JSON.parse((e && e.postData && e.postData.contents) || '{}');
    const props = PropertiesService.getScriptProperties();
    const expected = props.getProperty('TOKEN') || '';
    const folderId = props.getProperty('FOLDER_ID') || '';
    if (!expected || !folderId || !constantTimeEquals_(String(body.token || ''), expected)) {
      return json_({ok: false, error: 'Unauthorized'});
    }
    const folder = DriveApp.getFolderById(folderId);
    if (body.action === 'putSnapshots') {
      const allowed = Array.isArray(body.names) && body.names.length === 3;
      if (!allowed) return json_({ok: false, error: 'Invalid snapshot names'});
      const data = String(body.data || '');
      if (!data || data.length > 45 * 1024 * 1024 || !/^[A-Za-z0-9+/=]+$/.test(data)) {
        throw new Error('Payload rejected');
      }
      const output = [];
      body.names.forEach(function(rawName) {
        const name = String(rawName || '');
        if (!/^VETENT_JR_FULL_MEMORY_(LATEST|DAILY_\d{4}-\d{2}-\d{2}|MONTHLY_\d{4}-\d{2})\.vjm\.enc$/.test(name)) {
          throw new Error('Filename rejected');
        }
        const existing = folder.getFilesByName(name);
        let file;
        if (existing.hasNext()) {
          file = existing.next();
          while (existing.hasNext()) existing.next().setTrashed(true);
          file.setContent(data);
        } else {
          file = folder.createFile(name, data, MimeType.PLAIN_TEXT);
        }
        output.push({name: name, id: file.getId(), updated: file.getLastUpdated().toISOString()});
      });
      pruneDaily_(folder, Number(body.dailyRetention || 45));
      return json_({ok: true, files: output});
    }
    if (body.action === 'getLatest') {
      const files = folder.getFilesByName('VETENT_JR_FULL_MEMORY_LATEST.vjm.enc');
      if (!files.hasNext()) return json_({ok: false, error: 'Latest backup not found'});
      let file = files.next();
      while (files.hasNext()) {
        const candidate = files.next();
        if (candidate.getLastUpdated().getTime() > file.getLastUpdated().getTime()) file = candidate;
      }
      const data = file.getBlob().getDataAsString('UTF-8');
      if (!data || data.length > 45 * 1024 * 1024) throw new Error('Backup file too large or empty');
      return json_({ok: true, data: data, modifiedTime: file.getLastUpdated().toISOString()});
    }
    return json_({ok: false, error: 'Unsupported action'});
  } catch (err) {
    return json_({ok: false, error: String(err && err.message ? err.message : err).slice(0, 400)});
  }
}

function pruneDaily_(folder, retentionDays) {
  const keepDays = Math.max(7, Math.min(3650, retentionDays));
  const cutoff = new Date();
  cutoff.setUTCDate(cutoff.getUTCDate() - keepDays);
  const files = folder.getFiles();
  while (files.hasNext()) {
    const file = files.next();
    const match = file.getName().match(/^VETENT_JR_FULL_MEMORY_DAILY_(\d{4}-\d{2}-\d{2})\.vjm\.enc$/);
    if (!match) continue;
    const day = new Date(match[1] + 'T00:00:00Z');
    if (!isNaN(day.getTime()) && day < cutoff) file.setTrashed(true);
  }
}

function constantTimeEquals_(a, b) {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

function json_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}
