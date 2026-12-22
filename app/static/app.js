const $ = id => document.getElementById(id);
const IMPORT_LABEL = 'Import and append';
let activeJob = null;
function showError(message) { $('error').textContent = message; $('error').hidden = false; }
async function api(url, options) {
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(typeof data.detail === 'string' ? data.detail : 'Request failed. Check the inputs.');
    error.status = response.status;
    throw error;
  }
  return data;
}
function finishJob() {
  activeJob = null;
  sessionStorage.removeItem('csbJob');
  $('import-button').disabled = false;
  $('import-button').textContent = IMPORT_LABEL;
}
async function poll() {
  if (!activeJob) return;
  try {
    const job = await api(`/api/imports/${activeJob}`);
    $('progress-section').hidden = false;
    $('progress').max = Math.max(job.total, 1);
    $('progress').value = job.processed;
    $('progress-count').textContent = `${job.processed} / ${job.total} PDFs`;
    $('progress-message').textContent = job.status === 'complete'
      ? (job.total ? 'Import complete' : 'No PDFs found')
      : job.message;
    $('stats').textContent = `${job.appended} added · ${job.skipped || 0} already in sheet · ${job.failed} failed`;
    $('error').hidden = true;
    if (job.status === 'running') return setTimeout(poll, 1200);
    const failures = job.results.filter(item => item.status === 'failed');
    const messages = failures.slice(0, 3).map(item => `${item.name}: ${item.message}`);
    if (failures.length > 3) messages.push(`And ${failures.length - 3} more failed files.`);
    if (job.status === 'error' && !failures.some(item => item.message === job.message)) messages.unshift(job.message);
    if (messages.length) showError(messages.join('\n'));
    finishJob();
  } catch (error) {
    if (error.status === 404) {
      finishJob();
      showError(error.message);
      return;
    }
    showError(`${error.message} Progress will retry in 5 seconds.`);
    setTimeout(poll, 5000);
  }
}
$('import-form').addEventListener('submit', async event => {
  event.preventDefault();
  $('error').hidden = true;
  $('import-button').disabled = true;
  $('import-button').textContent = 'Importing…';
  try {
    const { job_id } = await api('/api/imports', {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({folder:$('folder').value.trim(), recursive:$('recursive').checked})});
    activeJob = job_id;
    $('progress-section').hidden = true;
    sessionStorage.setItem('csbJob', job_id);
    poll();
  } catch (error) { showError(error.message); finishJob(); }
});
async function init() {
  try {
    const config = await api('/api/config');
    localStorage.removeItem('csbFolder');
    $('folder').value = '';
    $('sheet-link').href = `https://docs.google.com/spreadsheets/d/${config.spreadsheet_id}/edit#gid=${config.gid}`;
    $('setup').hidden = config.google_configured;
    $('import-button').disabled = false;
    activeJob = sessionStorage.getItem('csbJob');
    if (activeJob) {
      $('import-button').disabled = true;
      $('import-button').textContent = 'Importing…';
      poll();
    }
  } catch (error) { showError(error.message); }
}
init();
