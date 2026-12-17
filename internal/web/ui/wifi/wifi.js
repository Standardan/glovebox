'use strict';

const $ = selector => document.querySelector(selector);
const dialog = $('#sheet');
const form = $('#network');
const fields = form.elements;
let saved = [], nearby = [], state = {}, selected;
let editing = false, busy = false, scanning = false;
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text != null) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function icon(id) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('aria-hidden','true');
  const use = document.createElementNS(ns,'use');
  use.setAttribute('href','#' + id);
  svg.append(use);
  return svg;
}

async function request(path, change) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), change ? 80000 : 18000);
  try {
    const response = await fetch('/api/wifi' + path, {
      cache: 'no-store', signal: controller.signal,
      ...(change ? {method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(change)} : {})
    });
    if (!response.ok) throw new Error((await response.text()).trim() || 'Request failed');
    return await response.json();
  } finally { clearTimeout(timer); }
}

function message(text = '', error = false) {
  const notice = $('#notice');
  notice.textContent = text;
  notice.classList.toggle('error',error);
  notice.hidden = !text;
}

function networkRow(p, known) {
  const active = state.connected && state.ssid === p.ssid;
  const row = node('button',null,active ? 'row active' : 'row');
  const label = node('span',p.ssid);
  const signal = nearby.find(n => n.ssid === p.ssid)?.signal;
  const details = [];
  if (active) details.push('Connected');
  if (p.preferred) details.push('Preferred');
  if (p.hidden) details.push('Hidden');
  if (signal != null) details.push(signal + '% signal');
  else if (!active) details.push('Out of range');
  if (!p.secure) details.push('Open');
  else if (!known) details.push('Secured');
  label.append(node('small',details.join(' · ')));
  row.append(icon('wifi'), label);
  if (p.secure) {
    row.append(icon('lock'));
    row.setAttribute('aria-label',p.ssid + ', secured, ' + details.join(', '));
  }
  row.append(icon('right'));
  row.onclick = () => show(p, known);
  return row;
}

function render() {
  $('#controls').hidden = false;
  $('#add').disabled = false;
  $('#link').classList.toggle('online',state.connected);
  $('#state').textContent = state.connected ? 'Connected' : 'Offline';
  $('#current').textContent = state.connected ? state.ssid : 'No network';
  $('#vpn').hidden = !state.vpn_locked;
  $('#vpn').textContent = state.tunnel_up ? 'VPN only · Tailscale interface up' : 'VPN only · Waiting for Tailscale';
  $('#address').textContent = state.connected ? state.address || 'Waiting for an IP address' : 'Choose a network below.';
  $('#private').textContent = state.access_point || 'Private access point';
  $('#count').textContent = saved.length;
  const rows = saved.slice().sort((a,b) => Number(b.ssid === state.ssid) - Number(a.ssid === state.ssid));
  $('#saved').replaceChildren(...rows.map(p => networkRow(p,true)));
  if (!rows.length) $('#saved').append(node('p','Saved networks will reconnect automatically.','empty'));
  const other = nearby.filter(n => n.ssid !== state.access_point && !saved.some(p => p.ssid === n.ssid));
  $('#nearby').replaceChildren(...other.map(p => networkRow(p,false)));
  if (!other.length) $('#nearby').append(node('p',scanning ? 'Scanning for networks…' : 'No other networks found. Try a scan or add one by name.','empty'));
}

async function refresh() {
  const [status, profiles] = await Promise.all([request(''),request('/saved')]);
  state = status;
  saved = profiles;
  render();
}

async function scan() {
  if (scanning || busy) return;
  scanning = true;
  $('#scan').disabled = true;
  $('#scan span').textContent = 'Scanning…';
  render();
  try {
    nearby = (await request('/networks')) || [];
    message();
    await refresh();
  } catch {
    message('Couldn’t refresh nearby networks. Try Scan again or enter a name manually.',true);
  } finally {
    scanning = false;
    $('#scan').disabled = false;
    $('#scan span').textContent = 'Scan';
    render();
  }
}

function action(label, style, fn, submit = false) {
  const button = node('button',label,style);
  button.type = submit ? 'submit' : 'button';
  if (fn) button.onclick = fn;
  $('#actions').append(button);
}

function securityChanged() {
  const secure = fields.security.value === 'wpa';
  $('#secret').hidden = !secure;
  fields.password.disabled = !secure;
  fields.password.required = secure;
  if (!secure) fields.password.value = '';
}

function show(profile, known, mode = known ? 'details' : 'add') {
  selected = profile;
  editing = mode === 'add' || mode === 'edit';
  form.reset();
  fields.password.type = 'password';
  $('#reveal').textContent = 'Show';
  $('#sheet .error').hidden = true;
  $('#fields').hidden = !editing;
  $('#actions').replaceChildren();
  $('#title').textContent = profile?.ssid || 'Add network';
  $('#nameRow').hidden = !!profile;
  fields.ssid.disabled = !!profile;
  fields.ssid.value = profile?.ssid || '';
  fields.preferred.checked = !!profile?.preferred;
  fields.hiddenNet.checked = !!profile?.hidden;
  fields.security.value = profile?.secure === false ? 'open' : 'wpa';
  securityChanged();
  if (!editing) fields.password.disabled = true;
  if (mode === 'forget') {
    $('#hint').textContent = 'Glovebox will remove the saved credentials and disconnect if this network is in use.';
    action('Forget network','danger',() => apply('forget'));
    action('Cancel','',() => show(profile,true));
  } else if (editing) {
    $('#hint').textContent = known ? 'Re-enter the password to update this network.' : 'Glovebox will reconnect automatically when this network is in range.';
    action('Save & connect','primary',null,true);
    action('Save without connecting','',() => { if (form.reportValidity()) apply('save'); });
  } else {
    const active = state.connected && state.ssid === profile.ssid;
    $('#hint').textContent = [active ? 'Connected' : 'Saved',profile.secure ? 'Secured' : 'Open',profile.preferred && 'Preferred'].filter(Boolean).join(' · ');
    if (!active) action('Connect','primary',() => apply('connect'));
    action('Edit network',active ? 'primary' : '',() => show(profile,true,'edit'));
    action('Forget network','danger',() => show(profile,true,'forget'));
  }
  if (!dialog.open) dialog.showModal();
}

async function apply(operation) {
  if (busy) return;
  const ssid = selected?.ssid ?? fields.ssid.value;
  const payload = {action: operation, ssid};
  const error = $('#sheet .error');
  function warn(text) { error.textContent = text; error.hidden = false; }
  if (editing) {
    if (!selected && saved.some(n => n.ssid === ssid)) return warn('Already saved. Select it under Saved networks to edit it.');
    payload.hidden = fields.hiddenNet.checked;
    payload.preferred = fields.preferred.checked;
    payload.password = fields.security.value === 'wpa' ? fields.password.value : '';
  }
  const joining = ['connect','join'].includes(operation);
  const old = state.last_join?.at;
  busy = true;
  error.hidden = true;
  const controls = Array.from(form.querySelectorAll('button,input,select')).filter(e => !e.disabled);
  controls.forEach(e => e.disabled = true);
  const previousHint = $('#hint').textContent;
  $('#hint').textContent = joining ? 'Connecting… If the radio changes channel, rejoin the Glovebox network.' : 'Saving changes…';
  try {
    let result;
    try { result = await request('/saved',payload); }
    catch (e) {
      // The single radio can briefly drop the phone while moving channels.
      // Only poll for the result. Replaying a write could undo another edit.
      if (!joining || !(e instanceof TypeError || e.name === 'AbortError')) throw e;
      for (let i=0; i<25 && !result; i++) {
        await sleep(2000);
        try {
          const last = (await request('')).last_join;
          if (last?.ssid === ssid && last.at !== old) result = last;
        } catch { break; }
      }
      if (!result) throw new Error('Rejoin the private Glovebox network and reload to check the connection.');
    }
    if (!result.ok) return warn(result.error || 'Could not update the network.');
    dialog.close();
    await refresh();
    message((joining ? 'Connected to ' : operation === 'forget' ? 'Forgot ' : 'Saved ') + ssid + '.');
  } catch (e) {
    const text = e instanceof TypeError || e.name === 'AbortError' ? 'Connection lost. Rejoin the Glovebox Wi-Fi and refresh.' : e.message;
    if (dialog.open) warn(text);
    else { message(text,true); $('#retry').hidden = false; }
  } finally {
    busy = false;
    controls.forEach(e => e.disabled = false);
    $('#hint').textContent = previousHint;
  }
}

$('#add').onclick = () => show(null,false);
$('#scan').onclick = scan;
$('.close').onclick = () => dialog.close();
dialog.oncancel = e => { if (busy) e.preventDefault(); };
dialog.onclose = () => { fields.password.value = ''; };
$('#reveal').onclick = () => {
  const visible = fields.password.type === 'text';
  fields.password.type = visible ? 'password' : 'text';
  $('#reveal').textContent = visible ? 'Show' : 'Hide';
};
fields.security.onchange = securityChanged;
form.onsubmit = e => { e.preventDefault(); if (editing) apply('join'); };

async function load() {
  $('#retry').hidden = true;
  try {
    await refresh();
    await scan();
  } catch (e) {
    $('#state').textContent = 'Unavailable';
    $('#address').textContent = 'Check the private hotspot.';
    message(e instanceof TypeError ? 'Join the Glovebox network and try again.' : e.message,true);
    $('#retry').hidden = false;
  }
}
$('#retry').onclick = load;
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && !busy && !dialog.open) load();
});
load();
