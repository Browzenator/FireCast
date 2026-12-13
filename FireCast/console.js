'use strict';
const $ = id => document.getElementById(id);
const $all = sel => [...document.querySelectorAll(sel)];
const video = $('preview'), list = $('videos'), modal = $('modal');
const wait = ms => new Promise(resolve => setTimeout(resolve,ms));
const state = { files:[], active:null, status:{}, info:null, mode:'auto', converting:false, intent:false, epoch:0, quitting:false };
const formats=$all('.formats [data-mode]');
const labels={original:'Original', '4k':'4K optimized', hd:'1080p'};
const percent=value=>Math.min(100,Math.max(0,Math.floor(Number(value)||0)))+'%';
const icon = (id,name) => $(id).querySelector('use').setAttribute('href','#i-'+name);
const clock = value => {
  let t = Math.max(0, Math.floor(Number.isFinite(value)?value:0));
  return (t>=3600 ? Math.floor(t/3600)+':':'') + String(Math.floor(t/60)%60).padStart(t>=3600?2:1,'0') + ':' + String(t%60).padStart(2,'0');
};
const size = bytes => (bytes>=1073741824?(bytes/1073741824).toFixed(2)+' GB':(bytes/1048576).toFixed(1)+' MB');
const fill = (el,val) => {
  if(val!==undefined) el.value=val;
  el.style.setProperty('--filled',100*el.value/Number(el.max)+'%');
};
let toastTimer;
function toast(text,ms=4200){
  clearTimeout(toastTimer); $('toast').textContent=text; $('toast').hidden=false;
  toastTimer=setTimeout(()=>$('toast').hidden=true,ms);
}
async function api(name,data={}){
  const r=await fetch('/api/'+name,{method:'POST',headers:{'X-FireCast':'1','Content-Type':'application/json'},body:JSON.stringify(data)});
  const v=await r.json();
  if(!r.ok) throw Error(v.error || 'Could not complete this action.');
  return v;
}
function run(action){return async e=>{try{await action(e)}catch(err){toast(err.message)}}}
function makeArt(){
  for(let i=0;i<22;i++){
    const el=document.createElementNS('http://www.w3.org/2000/svg','ellipse');
    for(const [k,v] of Object.entries({cx:210,cy:156,rx:76+i*4.6,ry:132+i*4.5,transform:'rotate('+(-34+i*1.5)+' 210 156)'}))el.setAttribute(k,v);
    $('art').appendChild(el);
  }
}
makeArt();

// Only request thumbnails for rows in or near the visible part of the list.
const images=new IntersectionObserver(entries=>{
  for(const e of entries)if(e.isIntersecting){
    const image=e.target; images.unobserve(image);
    image.onerror=()=>{image.removeAttribute('src');image.style.opacity='.3'};
    image.src=image.dataset.url;
  }
},{root:list,rootMargin:'90px'});
function drawList(){
  const words=$('filter').value.trim().toLowerCase().split(/\s+/);
  const files=state.files.filter(r=>words.every(word=>(r.title+' '+r.name+' '+r.folder).toLowerCase().includes(word)));
  $('count').textContent=files.length;
  images.disconnect(); list.replaceChildren(); list.scrollTop=0;
  const fragment=document.createDocumentFragment();
  for(const row of files){
    const item=document.createElement('button');
    item.className='clip';item.dataset.id=row.id;item.title=row.name;
    item.innerHTML='<img alt=""><span><b></b><small></small></span><svg aria-hidden="true"><use href="#i-check"/></svg>';
    item.querySelector('b').textContent=row.title;
    item.querySelector('small').textContent=row.name.split('.').pop().toUpperCase()+'  ·  '+size(row.size);
    const img=item.querySelector('img');img.dataset.url='/thumb/'+row.id; images.observe(img);
    item.addEventListener('click',()=>selectFile(row));fragment.append(item);
  }
  if(!files.length){
    const msg=document.createElement('p');msg.className='blank';
    msg.textContent=state.files.length?'No matching videos. Try another search.':'Choose Open file to add your first video.';
    fragment.append(msg);
  }
  list.append(fragment); highlight();
}
function highlight(){
  for(const b of list.children) if(b.dataset.id){
    const selected=b.dataset.id===state.active?.id;
    b.setAttribute('aria-current',String(selected));b.querySelector('svg').hidden=!selected;
    b.querySelector('svg').style.display=selected?'':'none';
  }
}
function showInfo(row,data){
  const properties=[row.name.split('.').pop().toUpperCase(),size(row.size)];
  if(data){
    const codec=({h264:'H.264',hevc:'HEVC'})[data.video] || data.video.toUpperCase();
    properties.push(data.width+' × '+data.height, codec, data.audio?data.audio.toUpperCase():'No audio');
  }
  $('meta').replaceChildren(...properties.map(value=>{const span=document.createElement('span');span.textContent=value;return span}));
}
function refreshCast(){
  $('cast').disabled=!state.active||state.converting;
  $('cast').setAttribute('aria-busy',String(state.converting));
  for(const button of formats)button.disabled=state.converting;
  if(!state.converting) $('cast').querySelector('span').textContent=state.status.media&&state.active?.id===state.status.id?'Cast again':'Cast to Fire TV';
}
function format(mode){
  state.mode=mode;
  for(const button of formats)button.setAttribute('aria-pressed',String(button.dataset.mode===mode));
  const autoHint={
    '4k':state.status.prefer_hd?'Auto will use 1080p for this TV until you disconnect.':'Auto will optimize this video for up to 4K and retry at 1080p if needed.',
    hd:'Auto will make a compatible copy up to 1080p.',
    original:'Auto will play the original and retry with a compatible copy if needed.'
  };
  const hints={
    auto:autoHint[state.info?.auto]||'FireCast will choose a playback format for this video.',
    original:'Streams your file at its original resolution and bitrate.',
    '4k':'Creates a separate MP4 up to 4K at a lower bitrate for large files.',
    hd:'Creates a separate H.264 MP4 up to 1080p.'
  };
  $('formatHint').textContent=state.active?hints[mode]:'';
}
for(const button of formats)button.onclick=()=>format(button.dataset.mode);
function emptyVideo(message,note){
  $('empty').hidden=false;$('empty').querySelector('strong').textContent=message;
  $('empty').querySelector('span').textContent=note;
  $('pcontrols').hidden=true;$('bigplay').hidden=true;
}
async function selectFile(row){
  state.epoch++;state.converting=false;state.active=row;state.info=null;
  document.dispatchEvent(new Event('firecast-selection'));
  video.pause();video.removeAttribute('src');video.removeAttribute('poster');
  $('title').textContent=row?.title || 'No video selected';$('meta').replaceChildren();
  $('title').title=row?.name||'';highlight();refreshCast();format('auto');
  if(!row){video.load();return emptyVideo('Drop a video here','Or choose Open file above.')}
  $('empty').hidden=true;$('pcontrols').hidden=false;$('bigplay').hidden=false;
  $('mute').hidden=false;showInfo(row);
  video.poster='/poster/'+row.id;video.src='/preview/'+row.id;video.load();previewTime();
  try{
    const info=await api('probe',{id:row.id});
    if(row!==state.active)return;
    state.info=info;showInfo(row,info);$('mute').hidden=!info.audio;
    if(!state.converting)format(state.mode);
    previewTime();
  }catch(e){if(row===state.active&&!state.converting)$('formatHint').textContent=e.message}
}
async function scan(focus){
  $('refresh').disabled=true;
  try{
    state.files=await api('scan');
    drawList();
    if(focus||!state.active||!state.files.find(r=>r.id===state.active.id))
      selectFile(state.files.find(r=>r.id===focus)||state.files[0]);
  }finally{$('refresh').disabled=false}
}
function add(row){
  if(!row)return;
  state.files=[row,...state.files.filter(r=>r.id!==row.id)];$('filter').value='';drawList();selectFile(row);
}
$('pick').onclick=run(async()=>{
  $('pick').disabled=true;
  try{add(await api('pick'))}finally{$('pick').disabled=false}
});
$('refresh').onclick=run(()=>scan());$('filter').oninput=drawList;
window.ondragover=e=>{e.preventDefault();if(e.dataTransfer.types.includes('Files'))$('drop').hidden=false};
window.ondragleave=e=>{if(e.relatedTarget===null)$('drop').hidden=true};
window.ondrop=run(async e=>{
  e.preventDefault();$('drop').hidden=true;
  const file=e.dataTransfer.files[0];if(!file)return;
  toast('Opening '+file.name+'…',120000);
  const response=await fetch('/drop/'+encodeURIComponent(file.name),{method:'POST',headers:{'X-FireCast':'1'},body:file});
  const value=await response.json();if(!response.ok)throw Error(value.error);
  $('toast').hidden=true;add(value);
});

// The local preview and the TV player have independent playback positions.
function previewTime(){
  const dur=video.duration||state.info?.duration||0;
  if(!dragging.has('position')){
    $('position').max=dur||1; fill($('position'),video.currentTime||0);
    $('pclock').textContent=clock(video.currentTime)+' / '+clock(dur);
  }
}
const dragging=new Set();
for(const el of $all('input[type=range]')){
  el.addEventListener('input',()=>{dragging.add(el.id);fill(el)});
  el.addEventListener('change',()=>dragging.delete(el.id));
  el.addEventListener('blur',()=>dragging.delete(el.id));
  el.addEventListener('pointercancel',()=>dragging.delete(el.id));
}
function previewState(){
  const playing=!video.paused&&!video.ended;
  $('stage').classList.toggle('playing',playing);
  $('bigplay').hidden=playing||!$('empty').hidden;
  icon('play',playing?'pause':'play');
}
video.onplay=video.onpause=video.onended=previewState;
video.ontimeupdate=video.onloadedmetadata=previewTime;
video.onerror=()=>{if(state.active && video.error)emptyVideo('Preview unavailable','Try casting this file with Auto.')};
$('position').oninput=()=>{$('pclock').textContent=clock(+$('position').value)+' / '+clock(video.duration)};
$('position').onchange=()=>{if(video.readyState)video.currentTime=+$('position').value};
video.onclick=$('play').onclick=$('bigplay').onclick=run(async()=>{if(video.paused)await video.play();else video.pause()});
$('mute').onclick=()=>{video.muted=!video.muted;icon('mute',video.muted?'mute':'audio')};
$('full').onclick=run(()=>document.fullscreenElement?document.exitFullscreen():$('stage').requestFullscreen());

// PC approval is always explicit, including when a cast is queued.
function guide(intent){
  state.intent=intent;$('guide').hidden=false;$('confirm').hidden=true;
  $('prompt').textContent=intent?'Select the matching code below to start this video.':'Select the code that matches your TV.';
  if(!modal.open)modal.showModal();
}
$('help').onclick=()=>guide(false);
$('quit').onclick=()=>{$('guide').hidden=true;$('confirm').hidden=false;modal.showModal()};
$('close').onclick=()=>modal.close();modal.onclose=()=>{state.intent=false};
$('exit').onclick=run(async()=>{
  modal.close();video.pause();state.quitting=true;$('offline').hidden=false;
  try{await api('quit')}catch{}
});
$('retry').onclick=()=>location.reload();
let lastCodes='-';
function drawCodes(codes){
  if(lastCodes===codes.join(','))return;
  lastCodes=codes.join(',');
  for(const group of $all('.codes')){
    group.replaceChildren();
    for(const code of codes){
      const b=document.createElement('button');b.className='code';b.textContent=code;
      b.title='Connect the screen showing '+code;
      b.onclick=run(async()=>{
        const castAfterPair=state.intent;
        await api('pair',{code});modal.close();await update();
        if(castAfterPair)await cast();
      });
      group.appendChild(b);
    }
  }
}
function playbackHint(s){
  if(!s.connected)return 'Open FireCast again in Silk on your TV.';
  if(!s.media)return 'Choose a video and click Cast to Fire TV.';
  if(s.fallback?.state==='working')return 'Auto is preparing a 1080p copy to retry playback. '+percent(s.fallback.percent);
  if(s.fallback?.state==='error')return s.fallback.message||'Could not prepare the 1080p copy.';
  if(s.error)return s.error;
  const current=labels[s.profile]||'Original';
  return s.auto?'Auto · '+current:current;
}
function displayStatus(s){
  const changed=state.status.prefer_hd!==s.prefer_hd;
  state.status=s;
  if(changed&&state.info&&state.mode==='auto'&&!state.converting)format('auto');
  const paired=s.paired;
  $('instructions').hidden=paired;$('linked').hidden=!paired;$('unpair').hidden=!paired;
  $('tvTitle').textContent=paired?'Fire TV':'Connect Fire TV';
  $('art').hidden=paired&&!!s.media;
  $('badge').classList.toggle('online',s.connected);
  $('badge').textContent=paired?(!s.connected?'Reconnecting':s.fallback?.state==='working'?'Retrying':({
    playing:'Playing',loading:'Loading',idle:'Connected',paused:'Paused',blocked:'Ready',error:'Error',ended:'Finished'
  })[s.status]):(s.waiting.length?'TV found':'Waiting');
  for(const address of $all('.address')) address.textContent=s.tv||s.warning;
  document.querySelector('.match').textContent=s.waiting.length?'Select the code shown on your TV.':'Select the code here when it appears on TV.';
  drawCodes(s.waiting);refreshCast();
  if(!paired)return;
  $('now').textContent=s.media?s.title.replace(/[-_]+/g,' '):'Ready to cast';
  const hint=playbackHint(s);
  if($('tvHint').textContent!==hint)$('tvHint').textContent=hint;
  $('remote').hidden=!s.media;
  if(!s.media)return;
  $('loop').setAttribute('aria-pressed',String(s.loop));
  icon('toggle',s.status==='playing'?'pause':'play');
  if(!dragging.has('scrub')){
    $('scrub').max=s.duration||1;fill($('scrub'),s.position);
    $('vclock').textContent=clock(s.position)+' / '+clock(s.duration);
  }
  if(!dragging.has('volume'))fill($('volume'),s.volume);
}
let misses=0,version=0;
async function update(){
  const stamp=++version;
  const s=await api('status');
  if(stamp===version&&!state.quitting){
    misses=0;$('offline').hidden=true;displayStatus(s);
  }
  return s;
}
async function poll(){
  if(state.quitting)return;
  try{await update()}catch{if(++misses>=3){modal.close();$('offline').hidden=false;video.pause()}}
  setTimeout(poll,650);
}
async function cast(){
  const file=state.active,mode=state.mode;
  if(!file||state.converting)return;
  if(!state.status.profile)return toast('Quit the older FireCast window and reopen Start-FireCast.cmd to use the new player.',8000);
  if(!state.status.connected){
    if(state.status.paired)return toast('Reopen the FireCast page on your TV or disconnect it first.');
    return guide(true);
  }
  const current=++state.epoch;
  video.pause();state.converting=true;
  const action=$('cast').querySelector('span');
  action.textContent='Preparing…';
  $('cast').style.setProperty('--filled','0%');
  refreshCast();
  try{
    let job;
    while(current===state.epoch){
      job=await api('prepare',{id:file.id,mode});
      if(current!==state.epoch)return;
      if(job.state==='ready')break;
      if(job.state!=='working')throw Error(job.message||'Unable to prepare this video.');
      const value=percent(job.percent);
      action.textContent='Preparing '+value;
      $('cast').style.setProperty('--filled',value);
      const hint=(labels[job.profile]||'Video')+' · '+(job.message||'Preparing a copy on this PC.');
      if($('formatHint').textContent!==hint)$('formatHint').textContent=hint;
      await wait(600);
    }
    if(current!==state.epoch)return;
    await api('cast',{id:file.id,mode,profile:job.profile});await update();
  }finally{
    if(current===state.epoch){state.converting=false;format(mode);refreshCast()}
  }
}
$('cast').onclick=run(cast);
$('unpair').onclick=run(async()=>{
  state.epoch++;state.converting=false;format(state.mode);refreshCast();
  await api('disconnect');await update();
});
async function control(action,value){
  await api('control',{media:state.status.media,action,value});if(action==='stop'||action==='loop')await update();
}
$('scrub').oninput=e=>{$('vclock').textContent=clock(+e.target.value)+' / '+clock(state.status.duration)};
$('scrub').onchange=run(e=>control('seek',+e.target.value));
$('volume').onchange=run(e=>control('volume',+e.target.value));
$('toggle').onclick=run(()=>control(state.status.status==='playing'?'pause':'play'));
$('stop').onclick=run(()=>control('stop'));
$('loop').onclick=run(()=>control('loop',state.status.loop?0:1));
window.onhashchange=run(()=>scan(location.hash.slice(1)));
(async()=>{
  try{const s=await update();await scan(location.hash.slice(1)||s.focus||s.id)}
  catch(e){toast(e.message)}
  poll();
})();
