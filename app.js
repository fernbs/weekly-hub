'use strict';
const $ = selector => document.querySelector(selector);
const paths = {
  tune:'M3 7h3m5 0h10M3 17h10m5 0h3M11 7a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0m7 10a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0',
  zoom:'M4 10V4h6M14 4h6v6M20 14v6h-6M10 20H4v-6',
  news:'M4 4h13v16H5a2 2 0 0 1-2-2V4zM17 8h4v10a2 2 0 0 1-2 2h-2M7 8h6M7 12h6M7 16h3',
  plans:'M12 22S4 15 4 9a8 8 0 0 1 16 0c0 6-8 13-8 13z M15 9a3 3 0 1 1-6 0 3 3 0 0 1 6 0',
  concerts:'M3 10v4m4-8v12m5-16v20m5-15v10m4-7v4',
  saved:'M5 4a1 1 0 0 1 1-1h12a1 1 0 0 1 1 1v17l-7-5-7 5z',
  menu:'M3 5h18M3 12h18M3 19h18',
  search:'M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0M16 16l5 5',
  sun:'M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0M12 1v2m0 18v2M1 12h2m18 0h2M4 4l1.5 1.5m13 13L20 20M4 20l1.5-1.5m13-13L20 4',
  moon:'M21 13A9 9 0 1 1 11 3a8 8 0 0 0 10 10z',
  close:'M6 6l12 12M6 18L18 6', up:'M5 11l7-7 7 7M12 4v16',
  arrow:'M5 19L19 5M6 5h13v13', down:'M6 9l6 6 6-6',
  calendar:'M3 5h18v16H3zM7 3v4m10-4v4M3 10h18',
  list:'M4 6h16M4 12h16M4 18h16', expand:'M3 3h18v7H3zM3 14h18v7H3z'
};
const icon = name => `<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[name]}"/></svg>`;
const esc = s => String(s ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const fold = s => String(s || '').normalize('NFD').replace(/\p{M}/gu,'').toLowerCase().trim();
const safe = url => /^https?:\/\/[^/\s]+/i.test(url || '');
const link = (url, text, cls='') => safe(url) ? `<a class="${cls}" href="${esc(url)}" target="_blank" rel="noopener noreferrer">${text}${cls ? icon('arrow') : ''}</a>` : cls ? '' : text;
const pretty = (date, options) => date.toLocaleDateString('es-ES', {timeZone:'Europe/Madrid',...options});
const dayKey = date => date.toLocaleDateString('sv-SE',{timeZone:'Europe/Madrid'});
const parsed = key => new Date(key+'T12:00:00Z');
const iso = s => /^\d{2}\/\d{2}\/\d{4}$/.test(s) ? s.split('/').reverse().join('-') : /^\d{4}-\d\d-\d\d/.test(s) ? s.slice(0,10) : '';
const short = key => key ? pretty(parsed(key),{day:'numeric',month:'short'}) : '';
const time = date => date.toLocaleTimeString('es-ES',{timeZone:'Europe/Madrid', hour:'2-digit', minute:'2-digit'});
const sections = {news:'Noticias', plans:'Planes', concerts:'Conciertos', saved:'Guardados'};
const hints = {news:'Titular, tema o medio', plans:'Plan, barrio o espacio', concerts:'Artista, sala o género', saved:'Buscar en guardados'};
const choices = {
  news:{all:'Resúmenes',theprp:'The PRP',today:'Hoy',short:'Titulares',es:'Fuente en español',en:'Fuente en inglés'},
  plans:{all:'Todos',weekend:'Fin de semana',free:'Gratis',new:'Nuevos',ending_soon:'Últimos días',ongoing:'En curso'},
  concerts:{all:'Por fecha',taste:'Por afinidad',weekend:'Fin de semana'},
  saved:{all:'Todo',news:'Noticias',plans:'Planes',concerts:'Conciertos'}
};
function read(key, fallback){
  try {return JSON.parse(localStorage.getItem('ferlin.'+key)) ?? fallback} catch {return fallback}
}
function persist(key, value){
  try {localStorage.setItem('ferlin.'+key,JSON.stringify(value)); return true}
  catch {message('No se pudo guardar en este dispositivo'); return false}
}
let timer;
function message(text){
  clearTimeout(timer);
  $('#toast').textContent=text;
  timer=setTimeout(()=>$('#toast').textContent='',2300);
}
const saved = new Map(read('bookmarks',[]));
let tastes=new Set(read('tastes',[]));
const preferred=x=>tastes.has(x.category)||tastes.has(x.topic);
function pickInterests(){
  const topics=new Set([...tastes,...states.plans.items.flatMap(x=>[x.topic,x.category]).filter(Boolean)]);
  $('#interests').innerHTML=[...topics].sort((a,b)=>a.localeCompare(b,'es')).map(t=>
    `<label><input type="checkbox" value="${esc(t)}" ${tastes.has(t)?'checked':''}><span class="pill">${esc(t)}</span></label>`).join('');
  $('#taste').returnValue='';
  $('#taste').showModal();
}
$('#cancel').innerHTML=icon('close');
$('#clear').onclick=()=>document.querySelectorAll('#interests input').forEach(el=>el.checked=false);
$('#taste').onclose=()=>{
  if($('#taste').returnValue!=='apply') return;
  const values=[...document.querySelectorAll('#interests input:checked')].map(el=>el.value);
  if(!persist('tastes',values)) return;
  tastes=new Set(values);
  controls();refresh();
  const matches=rows.filter(preferred).length;
  message(tastes.size?`${matches} planes afines en esta selección`:'Orden habitual restaurado');
};
const states = Object.fromEntries(Object.keys(sections).map(k=>[k,{filter:'all',select:'',q:'',limit:24,y:0,expanded:new Set(),dense:read(k+'.photoList',false)}]));
let tab, state, rows=[], today=dayKey(new Date());
function setTheme(light){
  document.documentElement.classList.toggle('light',light);
  $('#theme').innerHTML=icon(light?'moon':'sun');
  $('#theme').setAttribute('aria-label',light?'Tema oscuro':'Tema claro');
  $('meta[name=theme-color]').content=light?'#f6f4ee':'#101213';
}
setTheme(read('light',true));
$('#theme').onclick=()=>{const light=!document.documentElement.classList.contains('light'); setTheme(light); persist('light',light)};
$('nav').innerHTML=Object.entries(sections).map(([id,name])=>`<a href="#${id}">${icon(id)}${name}</a>`).join('');
const menu=$('#menu'), navigation=$('#sections'), actions=$('.actions');
const desktop=matchMedia('(min-width:820px)');
function toggleMenu(open){
  menu.setAttribute('aria-expanded',String(open));
  menu.setAttribute('aria-label',open?'Cerrar menú':'Abrir menú');
  menu.innerHTML=icon(open?'close':'menu');
  navigation.classList.toggle('open',open);
}
function layoutMenu(){
  toggleMenu(false);
  // Keep the tab order consistent with the header on both layouts.
  if(desktop.matches){
    actions.before(navigation);
    actions.prepend($('#theme'));
  }else{
    actions.after(navigation);
    navigation.append($('#theme'));
  }
}
layoutMenu();
desktop.addEventListener('change',layoutMenu);
menu.onclick=()=>toggleMenu(!navigation.classList.contains('open'));
navigation.addEventListener('click',event=>{
  if(!desktop.matches && event.target.closest('a')){
    toggleMenu(false);
    menu.focus({preventScroll:true});
  }
});
function closeOutside(event){
  if(!navigation.classList.contains('open')) return;
  // The button swaps its SVG before the click reaches the document.
  const path=event.composedPath();
  if(!path.includes(navigation) && !path.includes(menu)) toggleMenu(false);
}
document.addEventListener('click',closeOutside);
document.addEventListener('focusin',closeOutside);
document.addEventListener('keydown',event=>{
  if(event.key==='Escape' && navigation.classList.contains('open')){
    toggleMenu(false);
    menu.focus({preventScroll:true});
  }
});
for(const id of ['search','close','up']) $('#'+id).innerHTML=icon(id);

function normalize(kind,item,bucket=''){
  const start = iso(item.date_iso || item.date_start_raw);
  const end = iso(item.date_end_raw) || start;
  const key = kind+'|'+(kind==='concerts' ? [start,fold(item.artist),fold(item.venue)].join('|') : (item.url || item.title)+(kind==='plans'?'|'+fold(item.title):'')+(start?'|'+start:''));
  return {...item,kind,key,bucket,start,end};
}
async function load(kind){
  const s=states[kind];
  s.error=false;
  try{
    const response=await fetch('./data/'+kind+'.json',{cache:'no-cache'});
    if(!response.ok) throw Error();
    const data=await response.json();
    s.generated=new Date(data.generated.replace(/(\.\d{3})\d+/,'$1')+(/(?:Z|[+-]\d\d:\d\d)$/.test(data.generated)?'':'Z'));
    const items=kind==='plans' ? ['new','ending_soon','ongoing'].flatMap(b=>(data[b]||[]).map(x=>normalize(kind,x,b)))
      : data[kind==='news'?'articles':'concerts'].map(x=>normalize(kind,x));
    s.loaded=Date.now();
    s.items=[...new Map(items.map(x=>[x.key,x])).values()];
    if(kind==='news' && s.items.length){
      if(!s.items.some(complete)) s.filter='short';
      else if(s.filter==='short' && s.items.every(complete)) s.filter='all';
      for(const x of s.items){
        if(saved.has(x.key) && complete(x)) saved.set(x.key,x);
      }
    }
  }catch{s.error=true}
  if(tab===kind){controls(); paint()}
  else if(tab==='saved' && kind==='news') paint();
}
function weekend(x){
  if(!x.start) return false;
  const d=parsed(today);
  const offset=(7-d.getUTCDay())%7;
  d.setUTCDate(d.getUTCDate()+offset);
  const sunday=dayKey(d);
  d.setUTCDate(d.getUTCDate()-1);
  return x.start<=sunday && x.end>=dayKey(d);
}
function range(x){
  if(!x.start) return x.end?'Hasta el '+short(x.end):x.date_start||'Fecha por confirmar';
  if(x.start===x.end) return short(x.start);
  if(x.start<today) return 'Hasta el '+short(x.end);
  return short(x.start)+' – '+short(x.end);
}
function complete(x){return Boolean(x.que_paso && x.lectura && x.conclusion)}
function match(x){
  if(state.select && state.select!==x.category && state.select!==x.source && state.select!==x.date_iso?.slice(0,7)) return false;
  if(state.q && !fold([x.title,x.source,x.que_paso,x.lectura,x.conclusion,...(x.datos||[]),x.artist,x.genre,x.lineup,x.category,x.topic,x.venue,x.address,...(x.bullets||[])].join(' ')).includes(fold(state.q))) return false;
  const f=state.filter;
  if(tab==='news'){
    if(f==='short') return !complete(x);
    if(!complete(x)) return false;
    if(f==='theprp') return x.source==='The PRP';
    if(f==='today') return x.published && dayKey(new Date(x.published))===today;
    return f==='all'||x.language===f;
  }
  if(f==='all'||f==='taste') return true;
  if(tab==='saved') return f===x.kind;
  if(f==='weekend') return weekend(x);
  if(f==='ongoing') return x.start && x.start<=today && x.end>=today;
  if(f==='free') return /gratis|gratuit|^0\s*€/.test(fold(x.price));
  return f===x.bucket;
}
function controls(){
  const s=state;
  const select=$('#filters');
  select.replaceChildren();
  const options={plans:'Categoría',news:'Medio',concerts:'Mes'};
  if(tab==='plans' && s.items){
    const prefs=document.createElement('button');
    prefs.className='pill'+(tastes.size?' custom':'');
    prefs.innerHTML=icon('tune')+'Mis gustos'+(tastes.size?' · '+tastes.size:'');
    prefs.setAttribute('aria-haspopup','dialog');
    prefs.onclick=pickInterests;
    select.append(prefs);
  }
  if(options[tab] && s.items){
    const selectBox=document.createElement('select');
    selectBox.setAttribute('aria-label',options[tab]);
    selectBox.add(new Option(options[tab],''));
    const values=s.items.filter(x=>!x.end||x.end>=today).map(x=>tab==='news'?x.source:tab==='plans'?x.category:x.date_iso?.slice(0,7));
    for(const v of [...new Set(values.filter(Boolean))].sort((a,b)=>a.localeCompare(b,'es'))){
      selectBox.add(new Option(tab==='concerts'?pretty(parsed(v+'-01'),{month:'long',year:'numeric'}):v,v));
    }
    selectBox.value=s.select;
    selectBox.classList.toggle('chosen',!!s.select);
    selectBox.onchange=()=>{
      s.select=selectBox.value;
      if(tab==='news' && s.filter==='theprp'){
        s.filter='all';
        history.replaceState(null,'','#news');
      }
      selectBox.classList.toggle('chosen',!!s.select);
      refresh();
    };
    select.append(selectBox);
  }
  for(const [id,title] of Object.entries(choices[tab])){
    if(tab==='news' && id==='short' && !s.items?.some(x=>!complete(x))) continue;
    if(id==='weekend' && s.items && !s.items.some(weekend)) continue;
    const button=document.createElement('button');
    button.className='pill';
    button.textContent=tab==='news' && id==='short' && s.items ? title+' · '+s.items.filter(x=>!complete(x)).length : title;
    if(id==='theprp'){
      const count=s.items?.filter(x=>x.source==='The PRP' && complete(x)).length;
      if(!count && s.filter!==id) continue;
      button.textContent=title+' · '+(count||0);
    }
    button.dataset.id=id;
    button.onclick=()=>{
      s.filter=id;
      if(tab==='news'){
        if(id==='theprp'){
          s.select='';
          const media=select.querySelector('select');
          if(media){media.value='';media.classList.remove('chosen')}
        }
        history.replaceState(null,'',['today','theprp'].includes(id)?'#news/'+id:'#news');
      }
      refresh();
    };
    select.append(button);
  }
  if(tab==='news' && select.querySelector('[data-id="theprp"]')){
    // Keep the shortcut visible without horizontal scrolling on a phone.
    const media=select.querySelector('select');
    if(media) select.querySelector('[data-id="theprp"]').after(media);
  }
}
function refresh(){state.limit=24;paint()}
function photoURL(x){
  const u=x.image||x.image_url;
  return safe(u) && !/default-exposiciones|(?:^|\/)logo[-_.]|metalogo|placeholder/i.test(u)?u.replace(/^http:/i,'https:'):'';
}
function picture(x,i){
  const url=photoURL(x);
  if(!url) return '';
  const title=esc(x.title||x.artist);
  const poster=x.kind==='concerts' && url.startsWith('https://static.wixstatic.com/media/');
  return `<button type="button" class="photo${poster?' poster':''}" aria-label="Ampliar foto · ${title}">
    <img alt="" decoding="async" ${i===0?'fetchpriority="high"':i<3?'':'loading="lazy"'} referrerpolicy="no-referrer" src="${esc(url)}">
    <span>${icon('zoom')}</span></button>`;
}
const viewer=$('#viewer');
$('#dismiss').innerHTML=icon('close');
$('#dismiss').onclick=()=>viewer.close();
viewer.onclick=e=>{if(e.target===viewer) viewer.close()};
viewer.onclose=()=>$('#viewer img').removeAttribute('src');
function enlarge(x){
  $('#viewer img').referrerPolicy='no-referrer';
  $('#viewer img').src=photoURL(x);
  $('#viewer figcaption').textContent=[x.title||x.artist,x.image_source?'HoyMadrid':x.source].filter(Boolean).join(' · ');
  viewer.showModal();
}
$('#list').addEventListener('error',event=>{
  if(event.target.tagName==='IMG') event.target.closest('.photo')?.remove();
},true);
function saveButton(x){
  const on=saved.has(x.key);
  return `<button class="icon save" aria-pressed="${on}" aria-label="${on?'Quitar de guardados':'Guardar'} · ${esc(x.title||x.artist)}">${icon('saved')}</button>`;
}
function details(x,lines,title){
  return lines.length?`<details ${state.expanded.has(x.key)?'open':''}><summary>${title} ${icon('down')}</summary><ul>${lines.map(t=>`<li>${esc(t)}</li>`).join('')}</ul></details>`:'';
}
function briefing(x){
  const sections=[
    ['Qué ha pasado y los datos',[x.que_paso,...(x.datos||[])].join(' ')],
    ['Qué dicen esos datos',x.lectura],
    ['Conclusión',x.conclusion]
  ];
  return `<dl class="briefing">${sections.map(([title,text])=>
    `<div><dt>${title}</dt><dd>${esc(text)}</dd></div>`).join('')}</dl>`;
}
function story(x,i){
  const full=complete(x);
  const cover=full && i===0 && tab==='news' && !state.dense;
  const date=x.published && new Date(x.published);
  const when=date ? (dayKey(date)===today ? time(date) : short(dayKey(date))) : '';
  const summary=full?briefing(x):'';
  const compact=full && state.dense?`<details ${state.expanded.has(x.key)?'open':''}>
      <summary>Ver resumen ${icon('down')}</summary>${summary}</details>`:'';
  return `<article class="news ${cover?'cover':''}" data-row="${i}">
    <div class="visual">
      ${picture(x,i)}
      ${saveButton(x)}
      <div class="caption"><div class="meta"><strong>${esc(x.source)}</strong>${when}${x.language==='en'?' · EN':''}</div>
      <h2 lang="${x.language==='en'?'en':'es'}">${link(x.url,esc(x.title))}</h2></div>
    </div>
    <div class="content">
      ${state.dense?'':summary}
      <div class="bottom">${compact}${link(x.url,'Leer original','link')}</div>
    </div></article>`;
}
function venue(x){
  if(!x.venue) return '';
  const label=esc(x.venue);
  const map='https://www.google.com/maps/search/?api=1&query='+encodeURIComponent(x.venue+', Madrid, España');
  return `<p class="place">${icon('plans')}${fold(x.venue)==='madrid'?label:link(map,label)}</p>`;
}
function plan(x,i){
  const lines=[...new Set([x.why_go,...(x.bullets||[])].filter(Boolean))];
  return `<article class="plan" data-row="${i}">
    <div class="visual">${picture(x,i)}${saveButton(x)}
      <div class="caption"><div class="label">${esc(x.category||'Madrid')}${x.price && x.price!=='Consultar'?`<span class="price">${esc(x.price)}</span>`:''}</div>
      <h2>${link(x.url,esc(x.title))}</h2></div></div>
    <div class="content">
    <p class="range">${icon('calendar')}${esc(range(x))}${x.time?' · '+esc(x.time):''}</p>${venue(x)}
    ${lines.length?`<p class="lead">${esc(lines[0])}</p>`:''}
    <div class="meta">${preferred(x)?'<strong>Para ti</strong>':''}${esc([x.topic && x.topic!==x.category?x.topic:"",x.source].filter(Boolean).join(" · "))}</div>
    <div class="bottom">${details(x,state.dense?lines:lines.slice(1),'Detalles')}${link(x.url,'Ver plan','link')}</div>
  </div></article>`;
}
function gig(x,i){
  const date=x.start && parsed(x.start);
  const month=x.start.slice(0,7);
  const group=tab==='concerts' && state.filter==='all' && date && (!i||month!==rows[i-1].start.slice(0,7));
  const price=x.price && x.price!=='Consultar'?x.price:'';
  return `${group?`<h2 class="month">${pretty(date,{month:'long',year:'numeric'})}</h2>`:''}
  <article class="gig" data-row="${i}">
    <div class="visual">${picture(x,i)}${saveButton(x)}
      <div class="day">${date?`${pretty(date,{weekday:'short'})}<b>${date.getUTCDate()}</b>${pretty(date,{month:'short'})}`:'—'}</div>
      <div class="caption"><div class="label">${esc(x.genre||'En directo')}</div>
      <h2>${link(x.buy_link || x.listing_url,esc(x.artist))}</h2></div>
    </div>
    <div class="content">
      ${venue(x)}
      ${x.lineup && x.lineup!==x.artist?`<p class="meta">${esc(x.lineup)}</p>`:''}
      ${x.notes?`<p class="meta">${esc(x.notes)}</p>`:''}
      <div class="bottom"><span>${esc(x.source)}</span><strong class="price">${esc(price)}</strong>${link(x.buy_link || x.listing_url,x.buy_link?'Ver ficha':'Agenda','link')}</div>
    </div>
  </article>`;
}

function paint(){
  const s=state;
  document.body.classList.toggle('dense',s.dense);
  $('#density').innerHTML=icon(s.dense?'expand':'list')+(s.dense?'Revista':'Lista');
  $('#density').setAttribute('aria-label',s.dense?'Ver en modo revista':'Ver en modo lista');
  for(const button of document.querySelectorAll('#filters button[data-id]')) button.setAttribute('aria-pressed',String(button.dataset.id===s.filter));
  const when=s.generated;
  $('#stamp').textContent=when?'Actualizado '+(dayKey(when)===today?'a las '+time(when):'el '+short(dayKey(when))):'';
  const items=tab==='saved'?[...saved.values()].reverse():s.items;
  rows=(items||[]).filter(x=>(tab==='saved'||!x.end||x.end>=today)&&match(x));
  if(tab==='plans') rows.sort((a,b)=>Number(preferred(b))-Number(preferred(a)) ||
    Number(!a.end)-Number(!b.end) || (s.filter==='ending_soon' ? a.end.localeCompare(b.end) :
    (b.relevance||0)+2*!!photoURL(b)-(a.relevance||0)-2*!!photoURL(a) || Number(a.start>today)-Number(b.start>today) || a.end.localeCompare(b.end)));
  if(tab==='concerts') rows.sort((a,b)=>(s.filter==='taste'&&b.taste_score-a.taste_score)||a.start.localeCompare(b.start));
  const noun=tab==='news'?(s.filter==='short'?'titulares':'resúmenes'):sections[tab].toLowerCase();
  const singular={news:s.filter==='short'?'titular':'resumen',plans:'plan',concerts:'concierto',saved:'guardado'};
  $('#results').textContent=items?rows.length+' '+(rows.length===1?singular[tab]:noun):'';
  let html='';
  if(!items || !rows.length){
    const empty=tab==='saved'&&!saved.size;
    const label=s.error?'No hay conexión con la guía':!items?'Cargando…':empty?'Guarda lo que te interesa':'Sin coincidencias';
    const links=tab==='news' && !s.q && !s.select && s.filter!=='short' && s.items?.some(x=>!complete(x));
    const follow=s.error?'Reintentar':links?'Ver titulares':items&&!empty?'Quitar filtros':'';
    html=`<div class="empty">${icon(tab)}<h2>${label}</h2>${empty?'Toca el marcador de una tarjeta para volver a verla aquí, en este dispositivo.':''}${follow?`<button class="pill" id="reset">${follow}</button>`:''}</div>`;
  }else{
    html=rows.slice(0,s.limit).map((x,i)=>({news:story,plans:plan,concerts:gig})[x.kind](x,i)).join('');
    if(rows.length>s.limit) html+=`<button id="more" class="pill">Ver ${Math.min(24,rows.length-s.limit)} más ${icon('down')}</button>`;
  }
  $('#list').innerHTML=html;
}
$('#list').addEventListener('toggle',event=>{
  const details=event.target;
  if(details.tagName!=='DETAILS'||!details.isConnected) return;
  const item=rows[details.closest('article').dataset.row];
  if(details.open) state.expanded.add(item.key);
  else state.expanded.delete(item.key);
},true);
$('#list').onclick=event=>{
  const button=event.target.closest('button');
  if(!button) return;
  if(button.classList.contains('photo')){enlarge(rows[button.closest('article').dataset.row]);return}
  if(button.id==='more'){
    const firstNew=state.limit;
    state.limit+=24; paint();
    const item=$(`[data-row="${firstNew}"]`);
    if(item){item.tabIndex=-1;item.focus({preventScroll:true})}
  }else if(button.id==='reset'){
    if(state.error){load(tab);paint();return}
    if(tab==='news') history.replaceState(null,'','#news');
    const showLinks=tab==='news' && !state.q && !state.select && state.filter!=='short' && state.items?.some(x=>!complete(x));
    state.q='';state.select='';state.filter=showLinks?'short':'all';$('#query').value='';controls();refresh();
  }else if(button.classList.contains('save')){
    const x=rows[button.closest('article').dataset.row];
    const had=saved.has(x.key);
    if(had) saved.delete(x.key);
    else saved.set(x.key,x);
    if(!persist('bookmarks',[...saved])){
      if(had) saved.set(x.key,x); else saved.delete(x.key);
      return;
    }
    message(had?'Eliminado de guardados':'Guardado en este dispositivo');
    if(tab==='saved') paint();
    else button.outerHTML=saveButton(x);
  }
};
$('#density').onclick=()=>{state.dense=!state.dense;persist(tab+'.photoList',state.dense);paint()};
function search(open){
  $('#finder').hidden=!open;
  $('#search').setAttribute('aria-expanded',String(open));
  if(open){window.scrollTo(0,0);$('#query').focus()}
  else {state.q='';$('#query').value='';refresh();$('#search').focus()}
}
$('#search').onclick=()=>search($('#finder').hidden);
$('#close').onclick=()=>search(false);
$('#query').onkeydown=event=>{if(event.key==='Escape') search(false)};
$('#query').oninput=event=>{state.q=event.target.value;refresh()};
$('#up').onclick=()=>window.scrollTo({top:0,behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'instant':'smooth'});
addEventListener('scroll',()=>$('#up').hidden=scrollY<600,{passive:true});
function show(){
  if(navigation.classList.contains('open')) toggleMenu(false);
  if(viewer.open) viewer.close();
  if($('#taste').open) $('#taste').close('cancel');
  if(state) state.y=scrollY;
  const route=location.hash.slice(1);
  const newsFilter=/^news\/(today|theprp)$/.exec(route)?.[1];
  const key=newsFilter?'news':route;
  if(newsFilter){
    states.news.filter=newsFilter;
    states.news.select='';
    states.news.y=0;
  }else if(key==='news' && ['today','theprp'].includes(states.news.filter)) states.news.filter='all';
  tab=Object.hasOwn(sections,key)?key:'news';
  state=states[tab];
  document.body.dataset.view=tab;
  for(const a of document.querySelectorAll('nav a')){
    if(a.hash==='#'+tab) a.setAttribute('aria-current','page'); else a.removeAttribute('aria-current');
  }
  $('h1').textContent=sections[tab];
  document.title=sections[tab]+' · La Guía Ferlín';
  $('#kicker').textContent=({news:pretty(new Date(),{weekday:'long',day:'numeric',month:'long'}),plans:'Madrid · Agenda cultural',concerts:'Madrid · Metal y rock',saved:'En este dispositivo'})[tab];
  $('#query').placeholder=hints[tab];
  $('#query').value=state.q;
  $('#finder').hidden=!state.q;
  $('#search').setAttribute('aria-expanded',String(!!state.q));
  controls();paint();
  $('#filters').scrollLeft=0;
  const active=$('#filters [aria-pressed=true]');
  if(active && active.getBoundingClientRect().right>innerWidth) $('#filters').scrollLeft=active.offsetLeft-30;
  window.scrollTo(0,state.y);
}
history.scrollRestoration='manual';
addEventListener('hashchange',show);
document.addEventListener('visibilitychange',()=>{
  if(!document.hidden && today!==dayKey(new Date())){
    today=dayKey(new Date());
    show();['news','plans','concerts'].forEach(load);
  }else if(!document.hidden){
    for(const kind of ['news','plans','concerts']){
      if(Date.now()-(states[kind].loaded||0)>300000) load(kind);
    }
  }
});
show();
['news','plans','concerts'].forEach(load);
if('serviceWorker' in navigator){
  const sw=navigator.serviceWorker;
  const updating=!!sw.controller;
  let refreshing=false;
  sw.addEventListener('controllerchange',()=>{
    if(updating && !refreshing){refreshing=true;location.reload()}
  });
  sw.register('./sw.js',{updateViaCache:'none'}).catch(()=>{});
}
