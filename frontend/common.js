// Shared helpers used by index.html, customer.html and restaurant.html

const API_BASE = ''; // same origin as the backend server

const Auth = {
  getToken(){ return localStorage.getItem('ce_token'); },
  getUser(){
    const raw = localStorage.getItem('ce_user');
    return raw ? JSON.parse(raw) : null;
  },
  setSession(token, user){
    localStorage.setItem('ce_token', token);
    localStorage.setItem('ce_user', JSON.stringify(user));
  },
  clear(){
    localStorage.removeItem('ce_token');
    localStorage.removeItem('ce_user');
  },
  isCustomer(){
    const u = this.getUser();
    return u && (u.role === 'student' || u.role === 'teacher');
  },
  isRestaurant(){
    const u = this.getUser();
    return u && u.role === 'restaurant';
  }
};

async function api(path, { method = 'GET', body = null, auth = true } = {}){
  const headers = { 'Content-Type': 'application/json' };
  if (auth && Auth.getToken()){
    headers['Authorization'] = 'Bearer ' + Auth.getToken();
  }
  const res = await fetch(API_BASE + path, {
    method,
    headers,
    body: body ? JSON.stringify(body) : undefined
  });
  let data = {};
  try { data = await res.json(); } catch(e) { /* no body */ }
  if (!res.ok){
    throw new Error(data.error || `Request failed (${res.status})`);
  }
  return data;
}

function requireCustomer(){
  if (!Auth.getToken() || !Auth.isCustomer()){
    window.location.href = '/index.html';
  }
}
function requireRestaurant(){
  if (!Auth.getToken() || !Auth.isRestaurant()){
    window.location.href = '/index.html';
  }
}

function logout(){
  api('/api/logout', { method: 'POST' }).catch(()=>{});
  Auth.clear();
  window.location.href = '/index.html';
}

function showToast(msg){
  let t = document.getElementById('toast');
  if (!t){
    t = document.createElement('div');
    t.id = 'toast';
    t.className = 'toast';
    document.body.appendChild(t);
  }
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(t._timer);
  t._timer = setTimeout(()=> t.classList.remove('show'), 2600);
}

function escapeHtml(str){
  const div = document.createElement('div');
  div.textContent = str == null ? '' : String(str);
  return div.innerHTML;
}

function formatMoney(n){
  return '₹' + Number(n).toFixed(0);
}

function formatTime(iso){
  try{
    const d = new Date(iso);
    return d.toLocaleString(undefined, { hour:'2-digit', minute:'2-digit', day:'2-digit', month:'short' });
  } catch(e){ return iso; }
}

let _configCache = null;
async function getConfig(){
  if (_configCache) return _configCache;
  _configCache = await api('/api/config', { auth:false });
  return _configCache;
}

async function uploadImageFile(file){
  const form = new FormData();
  form.append('image', file);
  const res = await fetch(API_BASE + '/api/upload-image', {
    method: 'POST',
    headers: { 'Authorization': 'Bearer ' + Auth.getToken() },
    body: form
  });
  let data = {};
  try { data = await res.json(); } catch(e){ /* no body */ }
  if (!res.ok) throw new Error(data.error || `Upload failed (${res.status})`);
  return data.url;
}

let _razorpayScriptPromise = null;
function loadRazorpayScript(){
  if (window.Razorpay) return Promise.resolve();
  if (_razorpayScriptPromise) return _razorpayScriptPromise;
  _razorpayScriptPromise = new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = 'https://checkout.razorpay.com/v1/checkout.js';
    script.onload = resolve;
    script.onerror = () => reject(new Error('Could not load the payment checkout script — check your internet connection.'));
    document.head.appendChild(script);
  });
  return _razorpayScriptPromise;
}

function starsHtml(avg, count){
  if (avg == null){
    return `<span class="stars-none">No ratings yet</span>`;
  }
  const full = Math.round(avg);
  let s = '';
  for (let i = 1; i <= 5; i++) s += i <= full ? '★' : '☆';
  return `<span class="stars">${s}</span><span class="stars-num">${avg.toFixed(1)}${count != null ? ` (${count})` : ''}</span>`;
}

function crowdBadgeHtml(crowd){
  if (!crowd) return '';
  if (crowd.level === 'offline') return `<span class="crowd-badge crowd-offline">${crowd.label}</span>`;
  const waitText = crowd.wait_minutes ? ` · ~${crowd.wait_minutes} min wait` : '';
  return `<span class="crowd-badge crowd-${crowd.level}">${crowd.label}${waitText}</span>`;
}

function scheduledForDisplay(iso){
  try{
    const d = new Date(iso);
    return d.toLocaleString(undefined, { weekday:'short', hour:'2-digit', minute:'2-digit', day:'2-digit', month:'short' });
  }catch(e){ return iso; }
}

// value usable directly in an <input type="datetime-local" min="..."> / as its value
function localDatetimeValue(offsetMinutes){
  const d = new Date(Date.now() + (offsetMinutes||0)*60000);
  const pad = n => String(n).padStart(2,'0');
  return `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function renderTopbar(containerId, extraTabsHtml){
  const user = Auth.getUser();
  if (!user) return;
  const el = document.getElementById(containerId);
  el.innerHTML = `
    <div class="topbar">
      <div class="wrap row">
        <div class="brand"><span class="dot"></span> Campus Eats</div>
        <div class="user-chip">
          <span>${escapeHtml(user.name)}</span>
          <span class="role-tag">${user.role === 'restaurant' ? (user.restaurant ? escapeHtml(user.restaurant.name) : 'restaurant') : user.role}</span>
          <button class="logout" onclick="logout()">Log out</button>
        </div>
      </div>
      ${extraTabsHtml ? `<div class="wrap"><div class="tabs">${extraTabsHtml}</div></div>` : ''}
    </div>
  `;
}
