#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""通常のGoogle Chromeで動く YouTube Studio ミッドロール操作支援 v4.8 (2026年11月 ytve広告編集画面対応)。

Playwright / Selenium / remote debugging / 独自Chromeプロファイルを使わない。
Chromeの Apple Events JavaScript は、現在表示されている Studio のUIを調べ、
UI上のボタンをクリックし、広告スロットだけを識別するために利用する。ネットワークAPIやCookieには触れない。
新規スロットの選択後、macOSのSystem Eventsで右矢印キーを実際に送る。
時刻の直接入力モードはmacOSのSystem Eventsから実キーボード操作する（ユーザー環境で連投成功）。

YouTube StudioのUIに強く依存するため、本番での動作保証なし。まず保存なしで1件テスト。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import platform
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
LOG = HERE / '作業履歴.jsonl'
DONE = HERE / '保存確認済み.json'
DONE_UI = HERE / '保存UI確認済み.json'  # UI-confirmed, no post-save reload

VIDEO_RE = re.compile(r'/video/([\w-]{11})/(?:edit|monetization|earn|analytics)(?:[/?#]|$)', re.I)
TIME_RE = re.compile(r'^\d{1,3}:[0-5]\d(?::[0-5]\d)?$')

# All DOM searches are limited to the current tab; no requests, tokens, cookies, or private APIs.
JS_HELPERS = r'''
function deep(selector) {
  const result = [];
  const scan = (root) => {
    if (!root || !root.querySelectorAll) return;
    result.push(...root.querySelectorAll(selector));
    for (const el of root.querySelectorAll('*')) {
      if (el.shadowRoot) scan(el.shadowRoot);
    }
  };
  scan(document);
  return [...new Set(result)];
}
function within(root,selector) {
 const result=[];
 const scan=(base)=>{
  if(!base || !base.querySelectorAll)return;
  result.push(...base.querySelectorAll(selector));
  for(const el of base.querySelectorAll('*'))if(el.shadowRoot)scan(el.shadowRoot);
 };
 scan(root);if(root.shadowRoot)scan(root.shadowRoot);
 return [...new Set(result)];
}
function visible(el) {
  if (!el || !el.isConnected || !el.getClientRects().length) return false;
  let x = el;
  while (x && x.nodeType === 1) {
    const st = getComputedStyle(x);
    if (st.display === 'none' || st.visibility === 'hidden') return false;
    x = x.parentElement || (x.getRootNode().host || null);
  }
  return true;
}
function normalized(el) {
  return String(el.getAttribute('aria-label') || el.getAttribute('title') ||
   el.innerText || el.textContent || '').replace(/\s+/g,' ').trim();
}
function isEnabled(el) {
  return !(el.disabled || el.hasAttribute('disabled') ||
    el.getAttribute('aria-disabled') === 'true');
}
function clickMatch(pattern, exact=false) {
  const rx = new RegExp(pattern,'i');
  const items = deep('button, [role="button"], ytcp-button, ytcp-icon-button, a[href]')
   .filter(el => visible(el) && isEnabled(el))
   .map(el => ({el, name:normalized(el)}))
   .filter(x => x.name && (exact ? rx.test(x.name) && x.name.length < 60 : rx.test(x.name)));
  items.sort((a,b) => a.name.length - b.name.length);
  if (!items.length) return {ok:false, problem:'ボタン未検出', pattern};
  items[0].el.click();
  return {ok:true, text:items[0].name.slice(0,80), count:items.length};
}
// 2026-11 editor: <ytve-ad-breaks-editor-options-panel> owns
// <div class="ad-break-row">; its time control is
// <ytve-framestamp-input min-ms><ytve-formatted-input><input ...>
// with aria-label "分：秒：フレーム".  The last group is FRAMES, NOT SECONDS.
// Only inspect input controls bound to an ad-break-row. Never include the
// playhead/preview controls. Fail closed if a row has no unique value.
function adRoots(){
 const latest=deep('ytve-ad-breaks-editor-options-panel').filter(visible);
 if(latest.length)return latest;
 return deep('ytpp-ad-breaks-settings,ytcp-ad-breaks-settings').filter(visible);
}
function slotTime(el){
 if(!el)return '';
 const choices=[el.value,el.getAttribute?.('value'),el.getAttribute?.('aria-valuetext'),
     el.getAttribute?.('aria-label'),el.innerText,el.textContent];
 for(const v of choices){
  const t=String(v||'').replace(/[\u200e\u200f\u202a-\u202e]/g,'').replace(/\s+/g,'').trim();
  const full=t.match(/^(\d{1,5}):([0-5]\d):(\d{2})$/);
  if(full)return full[1].padStart(2,'0')+':'+full[2]+':'+full[3];
  if(/^\d{1,5}:[0-5]\d$/.test(t))return t;
 }
 return '';
}
function latestRows(){
 const panels=deep('ytve-ad-breaks-editor-options-panel').filter(visible);
 const result=[]; const seen=new Set();
 for(const root of panels){
  for(const row of within(root,'.ad-break-row')){
   if(!visible(row)||seen.has(row))continue;
   seen.add(row); result.push(row);
  }
 }
 return result;
}
function slotPairs(){
 const rows=latestRows();
 if(rows.length){
  const result=[], bad=[];
  for(let i=0;i<rows.length;i++){
   const row=rows[i];
   // Native HTML input is important: the formatted value is kept in .value.
   const fields=within(row,'ytve-framestamp-input input,ytve-formatted-input input')
    .filter(x=>visible(x) && !!slotTime(x));
   const unique=[...new Set(fields)];
   if(unique.length!==1){
    bad.push({index:i,inputs:unique.length,
      raw:within(row,'input').map(x=>String(x.value||'').slice(0,40))});
   }else result.push({row:row,el:unique[0]});
  }
  window.__rdeSlotScan={mode:'ytve-row',rows:rows.length,usable:result.length,bad:bad.slice(0,12)};
  window.__rdeFieldSource=bad.length?'ytve-rows-ambiguous':'ytve-rows';
  return bad.length?[]:result;
 }
 // Prior layouts: only take fields physically inside the old ad settings.
 const result=[];
 for(const root of adRoots()){
  if(root.tagName==='YTVE-AD-BREAKS-EDITOR-OPTIONS-PANEL')continue;
  const fs=within(root,'input,textarea').filter(visible).filter(x=>!!slotTime(x));
  for(const el of fs){
   if(result.some(x=>x.el===el))continue;
   result.push({row:null,el});
  }
 }
 window.__rdeSlotScan={mode:'legacy',rows:0,usable:result.length,bad:[]};
 window.__rdeFieldSource=result.length?'legacy-editor-root':'none';
 return result;
}
// Trust the before/after *multiset*, never a data-rde-* marker: Polymer can
// recycle marked row nodes after an insert, leaving a marker on an OLD row.
// An inserted row is actionable only if the old 82+ timestamps are intact,
// exactly one time is added, and that time belongs to one unambiguous row.
function freshSlotEvidence(){
 const prior=window.__rdeMidrollBaseline;
 const pairs=slotPairs();
 const fields=pairs.map(p=>slotTime(p.el));
 const fail=(problem,extras=[],lost=[])=>({ok:false,problem,fields,
    beforeCount:Array.isArray(prior)?prior.length:null,afterCount:pairs.length,
    extras:extras.map(p=>slotTime(p.el)),lost});
 if(!Array.isArray(prior)||!prior.length)
  return fail('挿入前のスロット時刻が保存されていません');
 if(window.__rdeFieldSource!=='ytve-rows')
  return fail('新しいYT枠の認識に失敗しました');
 if(pairs.length!==prior.length+1)
  return fail('広告行が正確に1件増えていません');
 const counts=new Map();
 for(const v of prior)counts.set(v,(counts.get(v)||0)+1);
 const extras=[];
 for(const pair of pairs){
   const v=slotTime(pair.el), c=counts.get(v)||0;
   if(c>0) counts.set(v,c-1);
   else extras.push(pair);
 }
 const lost=[];
 for(const [v,n] of counts)if(n>0)lost.push({value:v,count:n});
 if(lost.length||extras.length!==1)
  return fail('既存時刻の変更または複数行の変更を検出',extras,lost);
 const pick=extras[0],value=slotTime(pick.el);
 if(pairs.filter(p=>slotTime(p.el)===value).length!==1)
  return fail('新規時刻と既存時刻が重複し、行を安全に特定できません',extras,lost);
 return {ok:true,pair:pick,value,fields,beforeCount:prior.length,
  afterCount:pairs.length,markerMatches:pick.el.hasAttribute('data-rde-new-slot')||
    !!pick.row?.hasAttribute('data-rde-new-slot')};
}

function timeFields(){return slotPairs().map(x=>x.el)}
function slotInfo(){
 const pairs=slotPairs();
 return {roots:adRoots().length,source:window.__rdeFieldSource||'none',
  count:pairs.length,rows:latestRows().length,values:pairs.map(x=>slotTime(x.el)),
  scan:window.__rdeSlotScan||null,
  elements:pairs.slice(0,8).map(x=>({tag:x.el.tagName,time:slotTime(x.el),
    rowClass:x.row?String(x.row.className).slice(0,110):'',
    label:x.el.getAttribute('aria-label'),
    format:x.row?within(x.row,'ytve-framestamp-input').map(e=>({minMs:e.hasAttribute('min-ms')})):[]}))};
}
function durationSeconds(txt) {
  const s=String(txt || '').trim();
  if (!/^\d{1,3}:[0-5]\d(?::[0-5]\d)?$/.test(s)) return null;
  const nums=s.split(':').map(Number);
  return nums.reduce((a,b)=>a*60+b,0);
}
'''

# Embedded JavaScript always returns JSON text, so Python can parse failures cleanly.
JS_ACTIONS = {
'health': r'''
return {ok:location.hostname === 'studio.youtube.com', url:location.href,
 title:document.title, videos:deep('ytcp-video-row,ytcp-video-table-row').length};
''',
'list': r'''
const rows=deep('ytcp-video-row,ytcp-video-table-row,[data-video-id]');
const found=[]; const seen=new Set();
for(const row of rows) {
 if(!visible(row))continue;
 const links=within(row,'a[href]');
 const a=links.find(a => /\/video\/[\w-]{11}\/(edit|monetization|earn|analytics)/.test(a.href||''));
 if(!a)continue;
 const m=a.href.match(/\/video\/([\w-]{11})\//);
 if(!m||seen.has(m[1]))continue;
 seen.add(m[1]);
 const rowText=String(row.innerText||row.textContent||
   within(row,'span,div,ytcp-formatted-string').filter(el=>!within(el,'span,div').length)
   .map(el=>el.textContent||'').join(' ')).replace(/\s+/g,' ').slice(0,2500);
 const titleEl=links.find(x => x.id==='video-title') || a;
 const title0=(titleEl.getAttribute('title')||titleEl.textContent||'').trim();
 const title=(/^(詳細|Details|編集|Edit)$/.test(title0)?(rowText.split(/\s{2,}/)[0]||'タイトル取得不可'):title0||rowText).slice(0,160);
 const ts=[...rowText.matchAll(/(?<!\d)(?:\d{1,3}:)?[0-5]?\d:[0-5]\d(?!\d)/g)]
  .map(x=>durationSeconds(x[0])).filter(x=>x!==null && x>0 && x<1000000);
 found.push({id:m[1], url:a.href, title, duration:ts.length?Math.max(...ts):null});
}
if(!found.length) {
 for(const a of deep('a[href]').filter(visible)) {
   const m=(a.href||'').match(/\/video\/([\w-]{11})\/(?:edit|monetization|earn|analytics)/);
   if(!m||seen.has(m[1]))continue;
   seen.add(m[1]);
   found.push({id:m[1],url:a.href,title:normalized(a).slice(0,160),duration:null});
 }
}
return {ok:found.length>0, items:found, url:location.href};
''',
'next_page': r'''
const buttons=deep('button,[role="button"],ytcp-icon-button').filter(visible);
let btn=buttons.find(el => el.id==='navigate-after' ||
 /次のページ|次へ|Next page|Navigate after/i.test(normalized(el)));
if(!btn || !isEnabled(btn))return {ok:false};
btn.click(); return {ok:true};
''',
'open_monetization': r'''
const m=location.pathname.match(/\/video\/([\w-]{11})\//); if(!m)return {ok:false,problem:'動画ページではありません'};
const id=m[1];
const links=deep('a[href]').filter(el=>visible(el) &&
 el.href.includes('/video/'+id+'/') && /\/(monetization|earn)(?:[/?#]|$)/.test(el.href));
if(links.length){links[0].click();return {ok:true,via:'link'};}
return clickMatch('^(収益化|Monetization|Earn)$',true);
''',
'wait_monetization': r'''
const path=location.pathname;
const ready=/\/video\/[\w-]{11}\/(monetization|earn)(?:\/|$)/i.test(path);
const midrollVisible=/ミッドロール|動画の途中|mid.roll|Place ads during video/i.test(document.body.innerText||'');
return {ok:ready && document.readyState!=='loading' && midrollVisible,url:location.href,
readyState:document.readyState,midrollVisible};
''',
'click_manage': r'''
// YouTube Studio 2026-11 Japanese UI:
// "ミッドロール プレースメントを確認" is a *real* button nested in
// <ytcp-button><ytcp-button-shape><button>...<div class="ytcpButtonShapeImpl__button-text-content">
// Do not click the text DIV or container; click the innermost native button.
const patterns = [
 /ミッドロール\s*プレースメントを確認/i,
 /ミッドロール.{0,28}(?:配置|プレースメント).{0,18}(?:確認|管理|編集)/i,
 /(?:広告スロット|広告ブレーク).{0,18}(?:管理|編集|設定|確認)/i,
 /(?:Review|Check|Manage|Edit)\s+(?:mid[ -]?roll|ad\s+)?(?:placements?|slots?|breaks?)/i
];
const taglist='button,[role="button"],ytcp-button,ytcp-icon-button,ytcp-button-shape,tp-yt-paper-button';
const raw=deep(taglist).filter(el=>visible(el)&&isEnabled(el)).map(el=>({el,name:normalized(el)}));
const found=raw.filter(x=>x.name.length>0&&x.name.length<135&&patterns.some(p=>p.test(x.name)));
function priority(x){
 const n=x.name.replace(/\s/g,'');
 const exact=(n==='ミッドロールプレースメントを確認') ? 0:1;
 const native=(x.el.tagName==='BUTTON') ? 0 : x.el.getAttribute('role')==='button' ? 1:2;
 return exact*100+native*20+x.name.length/100;
}
found.sort((a,b)=>priority(a)-priority(b));
if(!found.length) return {ok:false,problem:'ミッドロールプレースメント確認ボタン未検出',url:location.href,
 available:raw.map(x=>x.name).filter(Boolean).slice(0,40)};
const chosen=found[0];
// Prefer a native button when the match was against the outer custom element.
let target=chosen.el;
if(target.tagName!=='BUTTON' && target.getAttribute('role')!=='button'){
 const inner=within(target,'button,[role="button"]').filter(x=>visible(x)&&isEnabled(x));
 const same=inner.find(x=>patterns.some(p=>p.test(normalized(x))));
 target=same||inner[0]||target;
}
if(target.tagName!=='BUTTON' && target.getAttribute('role')!=='button'){
 return {ok:false,problem:'一致したがクリック可能なbuttonがありません',name:chosen.name,tag:target.tagName};
}
target.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
target.focus({preventScroll:true});
target.click();
return {ok:true,text:chosen.name.slice(0,110),clickedTag:target.tagName,
 matchedCount:found.length,url:location.href};
''',
'check_midroll': r'''
const rx=/ミッドロール|mid.?roll|動画の途中|動画の再生中|動画内に広告|during (the )?video|Place ads/i;
function context(el){
 let a=el, best='';
 for(let i=0;i<6 && a;i++,a=a.parentElement||(a.getRootNode().host||null)){
  const label=[a.getAttribute?.('aria-label'),a.getAttribute?.('title'),
   a.innerText,a.textContent].filter(Boolean).join(' ').replace(/\s+/g,' ').trim();
  if(rx.test(label) && label.length<260){best=label;break;}
 }
 return best;
}
const check=deep('input[type="checkbox"],[role="checkbox"],[role="switch"],ytcp-checkbox,tp-yt-paper-checkbox,ytcp-toggle-button,md-checkbox')
 .filter(visible)
 .filter(el => !(el.tagName==='INPUT' && ((el.closest && el.closest('ytcp-checkbox,tp-yt-paper-checkbox,md-checkbox')) ||
 (el.getRootNode().host && /checkbox/i.test(el.getRootNode().host.tagName||'')))))
 .map(el=>({el,txt:context(el)})).filter(x=>x.txt&&rx.test(x.txt));
const known=check.map(x=>{
 const el=x.el;
 let state=typeof el.checked==='boolean'?el.checked:null;
 if(state===null){const ar=el.getAttribute('aria-checked');if(ar==='true'||ar==='false')state=ar==='true';}
 if(state===null){const input=within(el,'input[type="checkbox"], [role="checkbox"], [role="switch"]').find(x=>x!==el);
  if(input){state=typeof input.checked==='boolean'?input.checked: input.getAttribute('aria-checked')==='true'?true:input.getAttribute('aria-checked')==='false'?false:null;}}
 if(state===null && el.hasAttribute('checked'))state=true;
 if(state===null && el.hasAttribute('active'))state=true;
 return {el,state,txt:x.txt};
});
// Never change a toggle if its existing state cannot be determined.
const noDisabled=known.filter(x=>isEnabled(x.el));
if(noDisabled.length!==1) return {ok:false,problem:'midroll_checkbox_ambiguous',matches:noDisabled.map(x=>({text:x.txt.slice(0,160),checked:x.state}))};
const picked=noDisabled[0];
if(picked.state===null) return {ok:false,problem:'midroll_checkbox_state_unknown',text:picked.txt.slice(0,160)};
if(picked.state===true) return {ok:true,changed:false,checked:true,text:picked.txt.slice(0,160)};
picked.el.click();
return {ok:true,changed:true,checked:true,text:picked.txt.slice(0,160)};
''',
'diagnose': r'''
const controls=deep('button,[role="button"],a[href],ytcp-button,ytcp-icon-button,ytcp-checkbox,[role="checkbox"],input[type="checkbox"],tp-yt-paper-checkbox')
 .filter(visible).map(el=>({tag:el.tagName.toLowerCase(),name:normalized(el).slice(0,110),
 aria:el.getAttribute('aria-label'),checked:typeof el.checked==='boolean'?el.checked:el.getAttribute('aria-checked')}))
 .filter(o=>o.name||o.aria).slice(0,100);
const snippets=deep('label,span,ytcp-formatted-string,div').filter(visible)
 .map(el=>String(el.textContent||'').replace(/\s+/g,' ').trim())
 .filter(x=>x.length>2 && x.length<180 && /ミッドロール|動画の途中|広告スロット|広告ブレーク|mid.?roll|Manage.*ad/i.test(x))
 .filter((v,i,a)=>a.indexOf(v)===i).slice(0,30);
return {ok:true,url:location.href,title:document.title,controls,snippets,
 editorRoots:adRoots().length,
 editorRootTags:adRoots().map(x=>x.tagName),
 editorRows:latestRows().length,
 editorRowSamples:latestRows().slice(0,5).map(row=>({
  className:String(row.className||''),
  inputValues:within(row,'input').map(el=>({value:el.value,aria:el.getAttribute('aria-label')})),
  framestampAttrs:within(row,'ytve-framestamp-input').map(el=>({minMs:el.hasAttribute('min-ms')}))
 })),
 slotTimes:timeFields().map(slotTime),
 slotScan:slotInfo(), adBreakText:adRoots().map(x=>String(x.innerText||x.textContent||'').slice(0,2200)),
 allTimeInputs:deep('input,textarea').filter(visible).map(el=>(el.value||'').trim())
   .filter(v=>/^\d{1,3}:[0-5]\d(?::[0-5]\d)?$/.test(v)).slice(0,100),
 timeInputDetails:deep('input,textarea').filter(visible).filter(el=>slotTime(el))
   .slice(0,12).map(el=>{
    const path=[];let p=el;
    for(let i=0;i<8&&p;i++,p=p.parentElement||((p.getRootNode?.()||{}).host||null))
     path.push({tag:p.tagName||'',id:p.id||'',cls:String(p.className||'').slice(0,70),
       text:String(p.innerText||'').replace(/\s+/g,' ').slice(0,60)});
    return {value:slotTime(el),inputType:el.type||'',path};
   })};
''',
'manage_opened': r'''
const rx=/広告の挿入|広告を挿入|広告スロットを挿入|広告ブレークを挿入|広告スロットを追加|Insert\s+(?:ad\s+)?(?:slot|break)|Add\s+ad\s+(?:slot|break)/i;
const buttons=deep('button,[role="button"],ytcp-button,tp-yt-paper-button').filter(visible);
const hit=buttons.find(el=>rx.test(normalized(el)));
return {ok:!!hit,url:location.href,button:hit?normalized(hit).slice(0,100):null};
''',
'video_duration': r'''
const videoSecs=deep('video').map(x=>x.duration).filter(x=>Number.isFinite(x)&&x>=480&&x<1000000);
const timeTexts=deep('span,div,ytcp-text-dropdown-trigger,ytcp-formatted-string')
 .filter(visible).filter(el=>!el.children.length || el.children.length<2)
 .map(el=>String(el.textContent||'').trim())
 .filter(t=>/^\d{1,3}:[0-5]\d:[0-5]\d$/.test(t)).map(durationSeconds)
 .filter(x=>x>=480 && x<1000000);
return {ok:true,video:videoSecs.length?Math.max(...videoSecs):null,
 displayed:timeTexts.length?Math.max(...timeTexts):null,
 times:timeFields().map(slotTime)};
''',
'fields': r'''
const roots=adRoots();
const fs=timeFields();
const info=slotInfo();
const ok=roots.length>0 && fs.length>0 && window.__rdeFieldSource==='ytve-rows' &&
            info.rows===info.count && (!info.scan || !(info.scan.bad||[]).length);
return {ok,roots:roots.length,source:window.__rdeFieldSource||'none',
 playhead:[], // 新UIではプレーヘッドと広告行の入力欄を区別するため意図的に空
 fields:fs.map(slotTime),
 problem:ok?null:(!roots.length?'広告スロット一覧が見つかりません':
   !fs.length?'広告行の時刻を読み取れません':
   window.__rdeFieldSource!=='ytve-rows'?'旧構造または未確認の入力構造です':
   '一部の広告行の時刻を読めません'),
 scan:info};
''',
'mark_fields': r'''
const pairs=slotPairs(), fs=pairs.map(p=>p.el);
const scan=window.__rdeSlotScan||{};
if(scan.mode==='ytve-row' && (scan.bad||[]).length)
 return {ok:false,problem:'広告行の時刻をすべて読み取れません',scan};
if(!fs.length)return {ok:false,problem:'広告スロットを1件も特定できません',scan};
window.__rdeMidrollBaseline=fs.map(slotTime);
pairs.forEach(p=>{
 const el=p.el;
 el.removeAttribute('data-rde-new-slot'); el.setAttribute('data-rde-old-slot','1');
 if(p.row){p.row.removeAttribute('data-rde-new-slot');p.row.setAttribute('data-rde-old-slot','1');}
});
return {ok:true,n:fs.length,values:fs.map(slotTime),source:window.__rdeFieldSource||'none'};
''',
'insert': r'''
return clickMatch('広告の挿入|広告を挿入|広告スロットを挿入|広告ブレークを挿入|広告スロットを追加|Insert\\s+(?:ad\\s+)?(?:slot|break)|Add\\s+ad\\s+(?:slot|break)');
''',
'focus_fresh': r'''
const evidence=freshSlotEvidence();
if(!evidence.ok)return {ok:false,problem:evidence.problem,
 before:evidence.beforeCount,after:evidence.afterCount,
 added:evidence.extras,missing:evidence.lost};
const pick=evidence.pair, el=pick.el;
const row=pick.row;
if(!row)return {ok:false,problem:'広告行を特定できません'};
const beforeClick=evidence.value;
row.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
row.click(); // May reorder DOM; verify by multiset immediately after.
const next=freshSlotEvidence();
if(!next.ok)return {ok:false,problem:'行選択後に広告スロット一覧が変化しました',
 reason:next.problem,beforeClick,after:next.fields?.slice(0,5)};
return {ok:true,beforeClick,afterClick:next.value,
 selectedTag:row.tagName,selectedClass:String(row.className).slice(0,100),
 markerMatches:next.markerMatches,
 active:row.classList.contains('active')||row.hasAttribute('active'),
 activeTag:document.activeElement?.tagName||null};
''',
'dom_type_fresh': r'''
// Apply DOM input/change ONLY to verified NEW row; per-slot and batch integrity checked.
// This is not a native keypress. A custom element may reject untrusted input.
const target=String(__rdePayload.target||'');
if(!/^\d{2,5}:[0-5]\d:\d{2}$/.test(target))
 return {ok:false,problem:'入力対象時刻が不正です',target};
const evidence=freshSlotEvidence();
if(!evidence.ok)return {ok:false,problem:'差分検証に失敗',reason:evidence.problem};
const el=evidence.pair.el;
if(el.tagName!=='INPUT'||el.type!=='text'||!isEnabled(el))
 return {ok:false,problem:'新しい入力欄を確認できません',tag:el.tagName};
const oldValue=String(el.value||'');
const setter=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value')?.set;
if(typeof setter!=='function')return {ok:false,problem:'標準input.value setterを取得できません'};
try {
  el.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
  el.focus({preventScroll:true});
  setter.call(el,target);
  el.dispatchEvent(new InputEvent('input',{bubbles:true,composed:true,
    inputType:'insertReplacementText',data:target}));
  el.dispatchEvent(new Event('change',{bubbles:true,composed:true}));
  el.blur();
  return {ok:true,mode:'native_value_setter_with_input_change',target,
    oldValue,immediateValue:String(el.value||''),
    inputConnected:el.isConnected};
} catch(e) {return {ok:false,problem:'DOM入力例外',message:String(e)};}
''',
'focus_new_input': r'''
const evidence=freshSlotEvidence();
if(!evidence.ok)return {ok:false,problem:evidence.problem,
 before:evidence.beforeCount,after:evidence.afterCount,
 added:evidence.extras,missing:evidence.lost};
const el=evidence.pair.el;
if(el.tagName!=='INPUT'||el.type!=='text'||!isEnabled(el))
 return {ok:false,problem:'編集可能なテキスト入力欄ではありません',tag:el.tagName,type:el.type};
const label=el.getAttribute('aria-label')||'';
if(!/分.*秒.*フレーム|minute.*second.*frame/i.test(label))
 return {ok:false,problem:'分:秒:フレーム欄か確認できません',label};
el.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
el.focus({preventScroll:true});
el.select();
let activeEl=document.activeElement;
for(let i=0;i<12 && activeEl && activeEl.shadowRoot && activeEl.shadowRoot.activeElement;i++)
 activeEl=activeEl.shadowRoot.activeElement;
const active=activeEl===el || el.getRootNode().activeElement===el;
const selected=el.selectionStart===0 && el.selectionEnd===String(el.value||'').length;
const checked=freshSlotEvidence();
return {ok:active&&selected&&checked.ok&&checked.pair.el===el,
 before:evidence.value,afterFocus:checked.value||null,label,active,selected,
 matchedBy:'before_after_multiset',markerMatches:evidence.markerMatches,
 problem:!active?'入力欄にフォーカスできません':
  !selected?'入力欄の時刻全体を選択できません':
  !checked.ok?'フォーカス後に既存スロットが変化しました: '+checked.problem:
  checked.pair.el!==el?'フォーカス後に入力欄が変わりました':''};
''',
'verify_new_input_focus': r'''
// Read-only preflight, called immediately before System Events keystrokes.
// A rerender or app activation may have focused a preexisting ad row.
// In that case do NOT send Cmd+A or type any characters.
const evidence=freshSlotEvidence();
if(!evidence.ok)return {ok:false,reason:'差分から新しい広告行を特定できません',detail:evidence.problem};
const el=evidence.pair.el;
let active=document.activeElement;
for(let i=0;i<12 && active && active.shadowRoot && active.shadowRoot.activeElement;i++)
 active=active.shadowRoot.activeElement;
const actualFocused=(active===el)||(el.getRootNode().activeElement===el);
const text=String(el.value||'');
const fullySelected=(el.selectionStart===0 && el.selectionEnd===text.length && text.length>0);
return {ok:actualFocused&&fullySelected,reason:!actualFocused?'フォーカスが新規行から外れました':
 !fullySelected?'新規行の時刻全体が選択されていません':'',
 selectedValue:evidence.value,focused:actualFocused,selected:fullySelected,
 selectionStart:el.selectionStart,selectionEnd:el.selectionEnd,valueLength:text.length,
 rows:evidence.afterCount};
''',
'check_fresh': r'''
const evidence=freshSlotEvidence();
return {ok:evidence.ok,count:evidence.ok?1:0,
 value:evidence.ok?evidence.value:null, fields:evidence.fields,
 fallback:true,identity:'multiset-only',
 markerMatches:evidence.markerMatches||false,problem:evidence.problem||null,
 extras:evidence.extras||[],missing:evidence.lost||[]};
''',
'continue': r'''
return clickMatch('^(続行|Continue)$',true);
''',
'save': r'''
return clickMatch('^(保存|Save)$',true);
''',
'save_status': r'''
// Read-only acknowledgement: do not reopen the same video for verification.
// Accept only a clear save-complete UI signal, never mere click success.
const video=location.pathname.match(/\/video\/([\w-]{11})\//);
const buttons=deep('button,ytcp-button').filter(visible)
  .filter(el=>/^(保存|Save)$/i.test(normalized(el)));
const disabled=buttons.length>0 && buttons.every(el=>{
  const native=el.tagName==='BUTTON'?el:el.querySelector('button');
  return !isEnabled(el) || (native && !isEnabled(native));
});
const banners=deep('ytcp-snackbar,ytcp-toast,ytcp-message-banner,[role="status"],[role="alert"]')
  .filter(visible).map(normalized).filter(Boolean).slice(0,16);
const toast=banners.find(x=>/保存しました|保存されました|変更が保存されました|Changes saved|Saved successfully|Your changes have been saved/i.test(x));
const editing=deep('ytve-ad-breaks-editor-options-panel').some(visible);
return {ok:!!video && !editing && (disabled||!!toast),videoId:video?.[1]||null,
 buttonCount:buttons.length,disabled:!!disabled,toast:toast||null,editing};
''',
'editor_closed': r'''
const m=location.pathname.match(/\/video\/([\w-]{11})\//);
const edit=deep('ytve-ad-breaks-editor-options-panel').filter(visible);
const opened=deep('button').filter(visible).some(el => /広告スロットを挿入|Insert ad slot/i.test(normalized(el)));
return {ok:!!m && !edit.length && !opened, id:m?m[1]:null, remainingEditors:edit.length};
''',
}


def timestamp() -> str:
    return dt.datetime.now().isoformat(timespec='seconds')


def log(event: str, **kwargs) -> None:
    record = {'time': timestamp(), 'event': event, **kwargs}
    with LOG.open('a', encoding='utf-8') as f:
        f.write(json.dumps(record, ensure_ascii=False) + '\n')
    print(f'[{dt.datetime.now():%H:%M:%S}] {event} ' +
          ' '.join(f'{key}={val}' for key, val in kwargs.items()), flush=True)


def run_osa(src: str, timeout: int=30) -> str:
    p=subprocess.run(['/usr/bin/osascript','-e',src],text=True,capture_output=True,timeout=timeout)
    if p.returncode:
        raise RuntimeError('macOS/Chrome操作エラー: '+(p.stderr.strip() or p.stdout.strip())[:700])
    return p.stdout.strip()


def as_quoted(s: str) -> str:
    # AppleScript does not accept raw multiline source as a normal quoted string.
    s=s.replace('\r','')
    pieces=s.split('\n')
    return ' & return & '.join('"'+p.replace('\\','\\\\').replace('"','\\"')+'"' for p in pieces)


def chrome_js(action: str, payload: dict | None = None) -> dict:
    if action not in JS_ACTIONS:
        raise ValueError('不明な画面操作 '+action)
    js='(function(){\n'+JS_HELPERS+'\nconst __rdePayload='+json.dumps(payload or {},ensure_ascii=False)+';\n'+JS_ACTIONS[action]+'\n})()'
    js='JSON.stringify('+js+')'
    apples='tell application "Google Chrome"\n execute active tab of front window javascript '+as_quoted(js)+'\nend tell'
    try:
        result=run_osa(apples,timeout=35)
        return json.loads(result)
    except json.JSONDecodeError as ex:
        raise RuntimeError(f'Chromeから不正な応答: {result[:200]!r}') from ex


def chrome_url() -> str:
    return run_osa('tell application "Google Chrome" to get URL of active tab of front window')


def navigate(url: str, wait: float=1.3) -> None:
    parsed=urlparse(url)
    if parsed.scheme != 'https' or parsed.hostname != 'studio.youtube.com':
        raise RuntimeError('Studio以外のURLには移動しません: '+url)
    run_osa('tell application "Google Chrome" to set URL of active tab of front window to '+as_quoted(url))
    time.sleep(wait)


def activate_chrome() -> None:
    run_osa('tell application "Google Chrome" to activate',timeout=15)


def native_type_time(value: str) -> None:
    if not re.fullmatch(r'\d{2,5}:\d{2}:\d{2}',value):
        raise ValueError('時刻フォーマット不正 '+value)
    # CRITICAL v3.4: Do NOT call activate_chrome() here.
    # The JS focus on the new row was set immediately before this call.
    # Re-activating Chrome can restore the *previous* field's native focus
    # and overwrite that old timestamp (observed after 8 successful slots).
    # Instead confirm that Chrome is already the frontmost application.
    # System Events keystrokes are genuine macOS input and will go to the
    # currently focused Chrome control. Abort rather than focusing a new app.
    script='''tell application "System Events"
        set frontApp to name of first application process whose frontmost is true
        if frontApp is not "Google Chrome" then
            error "時刻入力直前にChrome以外が最前面です: " & frontApp
        end if
        keystroke "a" using command down
        delay 0.06
        keystroke "'''+value+'''"
        delay 0.08
        key code 48
    end tell'''
    run_osa(script,timeout=20)
    time.sleep(0.28)



def native_paste_time(value: str) -> None:
    """Paste one complete MM:SS:FF time into the currently selected new input.

    This is opt-in and always protected by the pre/post existing-slot guards.
    The clipboard is overwritten temporarily and restored best-effort.
    """
    if not re.fullmatch(r'\d{2,5}:\d{2}:\d{2}', value):
        raise ValueError('時刻フォーマット不正 '+value)
    apples = '''tell application "System Events"
  set frontApp to name of first application process whose frontmost is true
  if frontApp is not "Google Chrome" then error "時刻入力直前にChrome以外が最前面です: " & frontApp
end tell
set oldClipboardAvailable to false
try
  set oldClipboard to the clipboard as record
  set oldClipboardAvailable to true
on error
  try
    set oldClipboard to the clipboard
    set oldClipboardAvailable to true
  end try
end try
try
  set the clipboard to ''' + as_quoted(value) + '''
  delay 0.18
  tell application "System Events"
    set frontApp to name of first application process whose frontmost is true
    if frontApp is not "Google Chrome" then error "貼り付け直前にChrome以外が最前面です: " & frontApp
    keystroke "a" using command down
    delay 0.15
    keystroke "v" using command down
    delay 0.40
    key code 48
  end tell
on error errMsg number errNum
  if oldClipboardAvailable then
    try
      set the clipboard to oldClipboard
    end try
  end if
  error errMsg number errNum
end try
if oldClipboardAvailable then
  try
    set the clipboard to oldClipboard
  end try
end if'''
    run_osa(apples, timeout=25)
    time.sleep(0.50)


def native_type_time_slow(value: str) -> None:
    """Retry the formatted MM:SS:FF input with individually paced keys.

    Only after locating and focusing the original NEW slot; do not activate
    Chrome here, as that can restore focus to an unrelated saved row.
    """
    if not re.fullmatch(r'\d{2,5}:\d{2}:\d{2}', value):
        raise ValueError('時刻フォーマット不正 '+value)
    script=f"""tell application "System Events"
        set frontApp to name of first application process whose frontmost is true
        if frontApp is not "Google Chrome" then
            error "時刻入力直前にChrome以外が最前面です: " & frontApp
        end if
        keystroke "a" using command down
        delay 0.14
        repeat with charItem in (characters of {as_quoted(value)})
            keystroke (charItem as text)
            delay 0.13
        end repeat
        delay 0.16
        key code 48
    end tell"""
    run_osa(script,timeout=25)
    time.sleep(0.48)


def wait_action(action: str, timeout: float=12) -> dict:
    until=time.monotonic()+timeout
    last={}
    while time.monotonic()<until:
        last=chrome_js(action)
        if last.get('ok'):
            return last
        time.sleep(0.45)
    raise RuntimeError(f'{action} が見つかりません: {str(last)[:250]}')


def fmt(sec: int) -> str:
    return f'{sec//3600:02}:{sec//60%60:02}:{sec%60:02}'


def sec(s: str) -> int | None:
    s=str(s).strip()
    if not TIME_RE.fullmatch(s): return None
    p=list(map(int,s.split(':')))
    if len(p)==2:p.insert(0,0)
    return p[0]*3600+p[1]*60+p[2]


def frame_stamp(s: str) -> tuple[int, int] | None:
    """New YouTube editor field (min-ms): MM:SS:FF = minutes:seconds:frames.

    Returns whole seconds + frame index. The FPS is unknown, so the caller
    must verify the frame component did not change before using second deltas.
    """
    match=re.fullmatch(r'(\d{1,5}):([0-5]\d):(\d{2})',str(s).strip())
    if not match:
        return None
    minute,second,frame=map(int,match.groups())
    return minute*60+second, frame


def frame_time_at(second: int) -> str:
    if not isinstance(second,int) or second<0 or second>99*60+59:
        raise RuntimeError('安全のため、直接入力は00:00:00から99:59:00までに制限しています')
    return f'{second//60:02}:{second%60:02}:00'


def slot_delta(base: str, actual: str) -> int:
    a=frame_stamp(base); b=frame_stamp(actual)
    if a is None or b is None:
        raise RuntimeError(f'広告時刻を「分:秒:フレーム」で取得できません: {base!r} -> {actual!r}')
    if a[1]!=b[1]:
        raise RuntimeError(f'フレーム値が変化したため、秒換算を推測せず停止します: '
                           f'{base} -> {actual}。フレームレートの検証が必要です')
    return b[0]-a[0]


def saved_ids() -> set[str]:
    results=set()
    for path in (DONE,DONE_UI):
        try:
            data=json.loads(path.read_text(encoding='utf-8'))
            if isinstance(data,list):
                results.update(x for x in data if isinstance(x,str) and re.fullmatch(r'[\w-]{11}',x))
        except (FileNotFoundError,ValueError,TypeError):
            pass
    return results


def record_saved(id_:str, ui_only:bool=False) -> None:
    path=DONE_UI if ui_only else DONE
    try:
        items=set(json.loads(path.read_text(encoding='utf-8')))
    except (FileNotFoundError, ValueError, TypeError):
        items=set()
    items.add(id_)
    tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(sorted(items),ensure_ascii=False,indent=2),encoding='utf-8')
    tmp.replace(path)


def collect_videos(pages: int) -> list[dict]:
    items=[];seen=set()
    for page in range(1,pages+1):
        data=wait_action('list',timeout=18)
        incoming=data['items']
        for row in incoming:
            if not VIDEO_RE.search(row.get('url','')):continue
            if row['id'] in seen:continue
            seen.add(row['id']); items.append({**row, 'list_page':page})
        log('list_read',page=page,visible=len(incoming),total=len(items))
        if page==pages:break
        if not chrome_js('next_page').get('ok'):
            log('last_page',page=page)
            break
        old=[x['id'] for x in incoming]
        for attempt in range(25):
            time.sleep(0.6)
            nxt=chrome_js('list')
            if nxt.get('ok') and [x['id'] for x in nxt['items']]!=old:break
        else:
            raise RuntimeError('ページ切り替えを確認できません。動画一覧はここで停止')
    return items


def is_listing_url(url: str) -> bool:
    parsed=urlparse(url)
    if parsed.scheme != 'https' or parsed.hostname != 'studio.youtube.com':
        return False
    return not VIDEO_RE.search(url) and ('/videos' in parsed.path or '/content' in parsed.path)


def listing_id_list() -> list[str]:
    data=wait_action('list',timeout=20)
    return [item['id'] for item in data.get('items',[]) if re.fullmatch(r'[\w-]{11}',item.get('id',''))]


def return_to_listing(list_url: str, expected_from_video: str | None = None) -> None:
    """Use the exact originating list URL, not Chrome back/history.

    Refuse to leave an unexpected video/tab. Never switch among browser tabs.
    """
    if not is_listing_url(list_url):
        raise RuntimeError('元の動画一覧URLを確認できません: '+list_url)
    if expected_from_video:
        current=chrome_url()
        m=VIDEO_RE.search(current)
        if not m or m.group(1)!=expected_from_video:
            raise RuntimeError(f'対象動画が切り替わっています。一覧に戻る操作を中止: {current}')
    navigate(list_url,wait=1.7)
    ids=listing_id_list()
    log('returned_to_listing',url=chrome_url(),visible=len(ids),from_video=expected_from_video)


def open_list_page_for_item(list_url: str, item: dict) -> None:
    """Return to source list, paginate using visible UI, verify row before opening."""
    return_to_listing(list_url)
    page_index=int(item.get('list_page',1))
    if not 1<=page_index<=100:
        raise RuntimeError('動画一覧ページ番号が不正です')
    for n in range(1,page_index):
        prior=listing_id_list()
        result=chrome_js('next_page')
        if not result.get('ok'):
            raise RuntimeError(f'一覧の{n+1}ページ目へ移動できません')
        for _ in range(30):
            time.sleep(0.4)
            after=listing_id_list()
            if after!=prior:break
        else:
            raise RuntimeError('一覧のページ移動が更新されませんでした')
    ids=listing_id_list()
    if item['id'] not in ids:
        raise RuntimeError(f'予定した動画が一覧に表示されません（ページ{page_index}）: {item["id"]}。並び順変更の可能性があります')
    log('list_row_confirmed',id=item['id'],page=page_index,visible=len(ids),index=ids.index(item['id'])+1)


def write_diagnostic(label: str) -> str:
    """Inspect visible UI controls; never collect cookies/account credentials."""
    path = HERE / '画面診断_ミッドロール.json'
    try:
        data = chrome_js('diagnose')
        data['phase'] = label
        data['time'] = timestamp()
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        log('diagnostic_written', path=str(path), url=data.get('url'),
            controls=len(data.get('controls',[])))
        return str(path)
    except Exception as ex:
        log('diagnostic_failed', error=str(ex))
        return '(診断ファイル作成失敗)'


class MidrollUnavailable(RuntimeError):
    """The requested video has no visible mid-roll editor; no changes were made."""
    def __init__(self, reason: str, diagnostic_path: str):
        self.reason = reason
        self.diagnostic_path = diagnostic_path
        super().__init__(reason + ' / 診断: ' + diagnostic_path)


def open_manage(item:dict, skip_unavailable: bool=False) -> None:
    # Known Studio route (same logged-in regular Chrome). No login automation.
    id_ = item['id']
    if not re.fullmatch(r'[\w-]{11}',id_):
        raise RuntimeError('不正な動画ID')
    url = f'https://studio.youtube.com/video/{id_}/monetization/ads'
    navigate(url, wait=2)
    try:
        wait_action('wait_monetization', timeout=16)
    except RuntimeError as ex:
        # A short/ineligible video may not show any mid-roll wording at all.
        # Never confuse this with a login error or an unrelated Chrome tab.
        if skip_unavailable:
            info = chrome_js('health')
            current = chrome_url()
            matched = VIDEO_RE.search(current)
            on_expected_monetization = (matched is not None and matched.group(1) == id_ and
                                        re.search(r'/video/[\w-]{11}/(?:monetization|earn)(?:/|$)',current) is not None)
            if info.get('ok') and on_expected_monetization:
                # Retry passive readiness once before classifying unavailable.
                time.sleep(1.2)
                ready = chrome_js('wait_monetization')
                if not ready.get('ok') and ready.get('readyState') == 'complete' and not ready.get('midrollVisible'):
                    dest=write_diagnostic('midroll_section_missing_skipped')
                    log('midroll_section_unavailable',id=id_,reason='midroll_section_not_visible',
                        diagnostic=dest,edited=False)
                    raise MidrollUnavailable('収益化画面にミッドロール項目が表示されません（対象条件などは未確定）',dest) from ex
        dest = write_diagnostic('monetization_page')
        raise RuntimeError(f'収益化画面を確認できません: {ex} / 診断: {dest}') from ex
    time.sleep(0.8)
    # First look for the editor without mutating any settings.
    manage = chrome_js('click_manage')
    if not manage.get('ok') and skip_unavailable:
        # Give Studio time to render. If the control stays absent, skip ONLY
        # when the user explicitly selected --skip-unavailable-midroll.
        # Do not call check_midroll here: that action may change a checkbox.
        for _ in range(12):
            time.sleep(0.5)
            manage = chrome_js('click_manage')
            if manage.get('ok'):
                break
        if not manage.get('ok'):
            current = chrome_url()
            matched = VIDEO_RE.search(current)
            if not matched or matched.group(1) != id_:
                raise RuntimeError(f'動画ID不一致。予定={id_} / 現在={current}。スキップせず安全停止')
            dest = write_diagnostic('manage_unavailable_skipped')
            log('midroll_editor_unavailable', id=id_, duration=fmt(item['duration']) if item.get('duration') else '不明',
                reason=manage.get('problem','管理ボタン未検出'), diagnostic=dest, edited=False)
            raise MidrollUnavailable('ミッドロール管理ボタンが表示されません（対象外、収益化設定、表示遅延など原因は未確定）',dest)
    elif not manage.get('ok'):
        # Backward-compatible behavior without the opt-in skip flag.
        status = chrome_js('check_midroll')
        log('midroll_checkbox', **{k:v for k,v in status.items() if k != 'el'})
        if status.get('ok'):
            time.sleep(1.4)
            for _ in range(10):
                manage = chrome_js('click_manage')
                if manage.get('ok'):break
                time.sleep(0.5)
        if not manage.get('ok'):
            dest = write_diagnostic('manage_not_found')
            raise RuntimeError('「広告スロットを管理」ボタンが見つかりません。'+
               f'チェック状態: {status.get("problem", "確認済み")} / 診断: {dest}。'+
               ' Chromeの収益化画面でミッドロール項目が表示されているか確認してください。')
    current=chrome_url()
    matched=VIDEO_RE.search(current)
    if not matched or matched.group(1)!=id_:
        raise RuntimeError(f'動画ID不一致。予定={id_} / 現在={current}。安全停止')
    log('manage_clicked', id=id_, control=manage.get('text',''))
    try:
        wait_action('manage_opened', timeout=12)
    except RuntimeError as ex:
        dest = write_diagnostic('manage_click_no_editor')
        raise RuntimeError('管理ボタンのクリック後、広告の挿入画面が開きませんでした。'+
                           f'診断: {dest} / {ex}') from ex


def determine_duration(item:dict) -> int:
    duration=chrome_js('video_duration')
    row=item.get('duration')
    # Let the actual preview video load its metadata before deciding.
    if not duration.get('video') and not row:
        for _ in range(12):
            time.sleep(0.6)
            duration=chrome_js('video_duration')
            if duration.get('video'):
                break
    # Displayed timecodes can be existing slot timestamps; they are NOT authoritative durations.
    live=duration.get('video')
    if row and live and abs(row-live)>2:
        raise RuntimeError(f'動画時間が一致しません（一覧={fmt(row)} / 動画={fmt(live)}）。停止します')
    value=live or row
    slots=[frame_stamp(v)[0] for v in duration.get('times',[]) if frame_stamp(v) is not None]
    if slots and value and max(slots)>=value:
        raise RuntimeError(f'動画時間の認識がおかしい（推定={fmt(value)}、既存スロット={fmt(max(slots))}）。'
                           ' --duration HH:MM:SS を使ってください')
    if not value or value<480:
        raise RuntimeError('動画時間を読み取れません。推測で全長配置はしません')
    return int(value)


def native_right_arrows(count:int, key_delay:float=0.12) -> None:
    """Send physical Right Arrow keypresses to the already-active, normal Chrome.

    Do not send JavaScript KeyboardEvents. Real keyboard events are needed for
    the YouTube Studio video editor shortcut to function.
    """
    if not (0<=count<=10000):
        raise RuntimeError(f'矢印回数が範囲外: {count}')
    if count==0:
        return
    activate_chrome()
    for start in range(0,count,40):
        n=min(40,count-start)
        apples=f'''tell application "System Events"
  repeat {n} times
    key code 124
    delay {key_delay:.3f}
  end repeat
end tell'''
        run_osa(apples,timeout=max(20,int(n*key_delay)+15))
        time.sleep(0.18)


def field_values() -> list[str]:
    state=chrome_js('fields')
    if not state.get('ok'):
        raise RuntimeError('時刻欄を読み取れません')
    return state.get('fields',[])


def assert_same_editor(video_id: str) -> None:
    """Abort instead of touching another Chrome tab during a long series."""
    current=chrome_url()
    m=VIDEO_RE.search(current)
    if not current.startswith('https://studio.youtube.com/') or not m or m.group(1)!=video_id:
        raise RuntimeError(f'操作対象のChromeタブが変わりました。安全停止: {current}')
    if not chrome_js('manage_opened').get('ok'):
        raise RuntimeError('広告編集画面を確認できません。別のタブやページに移動した可能性があります')


def add_slot_by_arrows(arrow_count:int, arrow_delay:float) -> tuple[str,str,int]:
    """Insert one slot, select it, and move it by 0,1,2,... right arrows.

    The YouTube editor may asynchronously reset a just-created slot time when
    selected. So the base MUST be measured AFTER selection, not before.
    Only manual ad slot inputs are read, never the toolbar playhead input.
    Returns (selected_base_timecode, current_timecode, movement_seconds).
    """
    from collections import Counter
    before=field_values()
    status=chrome_js('fields')
    if status.get('source')!='ytve-rows':
        raise RuntimeError('2026年11月の ad-break-row 構造を検出できません。誤操作防止のため停止。'
            f' 検出={status.get("source")}; --inspect-editor で診断してください')
    marked=chrome_js('mark_fields')
    if not marked.get('ok') or marked.get('n')!=len(before):
        raise RuntimeError('挿入前の広告スロット欄を記録できません')
    wait_action('insert',timeout=10)
    fresh=wait_action('focus_fresh',timeout=8)
    time.sleep(0.35)
    selected=chrome_js('check_fresh')
    if not selected.get('ok') or len(selected.get('fields',[])) != len(before)+1:
        raise RuntimeError('新規広告スロットを選択できません。時刻欄を確認してください: '+str(selected)[:280])
    log('new_slot_identified_by_diff', value=selected.get('value'),
        markerMatches=selected.get('markerMatches'), before=len(before), after=len(selected.get('fields', [])))
    base=selected.get('value')
    if not isinstance(base,str) or frame_stamp(base) is None:
        raise RuntimeError('選択後の新規広告時刻が「分:秒:フレーム」ではありません: '+str(selected)[:250])
    # Reading after the click is critical! On the previous failed run, the
    # initial 15:09:20 became 00:00:00 when the row was selected, even
    # before a single Right Arrow was sent.
    if fresh.get('beforeClick') != selected.get('value'):
        log('slot_initial_changed_by_selection',before=fresh.get('beforeClick'),after=selected.get('value'))
    diff_added=Counter(selected['fields'])-Counter(before)
    diff_removed=Counter(before)-Counter(selected['fields'])
    if diff_added != Counter([selected['value']]) or diff_removed:
        log('slot_integrity_diff', phase='after_select',
            before_count=len(before), after_count=len(selected['fields']),
            removed=dict(diff_removed), added=dict(diff_added),
            selected=selected['value'],
            before_first=before[:4], after_first=selected['fields'][:4],
            before_last=before[-4:], after_last=selected['fields'][-4:])
        raise RuntimeError('挿入直後に広告スロットの差分が一致しません。'
             '既存の時刻が変化した可能性があるため保存しません。'
             f' 消失={dict(diff_removed)} / 追加={dict(diff_added)}。'
             ' 診断JSONをアップロードしてください')
    if arrow_count:
        native_right_arrows(arrow_count,arrow_delay)
        time.sleep(0.5)
    after=field_values()
    if len(after)!=len(before)+1:
        raise RuntimeError('矢印後のスロット件数が変化しました。保存しません')
    lost=Counter(before)-Counter(after)
    added=Counter(after)-Counter(before)
    if lost or sum(added.values())!=1:
        log('slot_integrity_diff', phase='after_arrows',
            before_count=len(before), after_count=len(after),
            removed=dict(lost), added=dict(added),
            before_first=before[:4], after_first=after[:4],
            before_last=before[-4:], after_last=after[-4:])
        raise RuntimeError('既存スロットが変化した可能性があります。保存しません。'
             f' 消失={dict(lost)} 差分={dict(added)}')
    actual=next(iter(added))
    movement=slot_delta(base,actual)
    if arrow_count and movement<=0:
        raise RuntimeError('右矢印キーで新しいスロットが進んでいません。'
            f' 基準={base} / {arrow_count}回後={actual}。'
            ' DevToolsを閉じ、Chromeの編集画面にキー入力できているか確認してください。')
    if arrow_count==0 and movement!=0:
        raise RuntimeError('0回の矢印なのに時刻が変化しました。保存しません')
    return base,actual,movement


def add_slot_by_native_time(target_seconds: int, input_style: str='keys') -> str:
    """Use the v4.2 keyboard fast path or the atomic-paste experiment.

    Before slow retry, all existing timestamps must be present and precisely
    one extra row must exist. The fresh-slot DOM guard then selects only that
    extra row. Never insert an extra slot as part of the retry.
    """
    from collections import Counter
    target=frame_time_at(target_seconds)
    before=field_values()
    baseline=Counter(before)
    if target in before:
        raise RuntimeError(f'広告スロット {target} は既にあります。重複を避けるため挿入しません')
    base, actual, _=add_slot_by_arrows(0, 0.12)
    # Keep the 50-slot-successful v4.2 first-attempt path unchanged.
    activate_chrome()
    focus=chrome_js('focus_new_input')
    if not focus.get('ok'):
        raise RuntimeError('新規時刻欄のフォーカスに失敗しました: '+str(focus)[:260])
    status=chrome_js('verify_new_input_focus')
    if not status.get('ok') or status.get('selectedValue')!=actual:
        log('native_focus_guard_abort',target=target,focus=focus,guard=status)
        raise RuntimeError('新しい時刻入力欄のフォーカスが維持されていません。'
                           '以前の行を書き換えないため、入力せず安全停止しました: '+str(status)[:260])
    if input_style=='paste':
        log('native_paste_attempt', target=target, old_count=len(before))
        native_paste_time(target)
    elif input_style=='dom':
        # DOM input is scoped to the one newly identified row; strict validation lives in main().
        # This operates only on the newly identified row, never on the old ones.
        result=chrome_js('dom_type_fresh',{'target':target})
        log('native_dom_attempt',target=target,result=result)
        if not result.get('ok'):
            raise RuntimeError('新規時刻欄へのDOM入力を開始できません。保存なしで停止: '+str(result)[:300])
    elif input_style=='keys':
        native_type_time(target)
    else:
        raise RuntimeError('未対応の時刻入力方式: '+str(input_style))

    def check_settled() -> list[str]:
        # Read twice on success; don't treat one transient DOM render as final.
        last=[]
        for _ in range(12):
            time.sleep(0.23)
            last=field_values()
            if len(last)==len(before)+1 and Counter(last)==baseline+Counter([target]):
                time.sleep(0.25)
                stable=field_values()
                if Counter(stable)==Counter(last):
                    return stable
                last=stable
        return last

    after=check_settled()
    if len(after)==len(before)+1 and Counter(after)==baseline+Counter([target]):
        return target

    missing=baseline-Counter(after)
    extras=Counter(after)-baseline
    if len(after)!=len(before)+1 or missing or sum(extras.values())!=1:
        log('slot_integrity_diff',phase='native_typed',target=target,
            before_count=len(before),after_count=len(after),
            removed=dict(missing),added=dict(extras),original=actual)
        raise RuntimeError(f'直接入力 {target} が確定しないか既存時刻が変わりました。'
                           f' 既存時刻の消失={dict(missing)} / 追加={dict(extras)}。保存しません')

    # A wrong-but-well-formed time exists on exactly one newly inserted row.
    # E.g. 00:20:00 -> 00:02:00 due to ytve's input mask racing native keys.
    wrong=next(iter(extras))
    if input_style in ('paste','dom'):
        log('native_'+input_style+'_not_confirmed',target=target,observed=wrong,
            old_slots_preserved=True, count=len(after))
        raise RuntimeError(f'{input_style}入力の時刻が一致しません。目標={target} / 実際={wrong}。'
                           '既存時刻は維持されています。保存せず停止しました。'
                           '新しい誤入力行を確認してください')
    log('native_time_retry_start',target=target,observed=wrong,
        mode='slow_keys_same_new_row',existing_count=len(before))
    # The baseline from mark_fields() still identifies the same one extra row.
    # Recheck focus + timestamp identity; if Polymer changed any other row,
    # these guards refuse to type, rather than overwriting old timecodes.
    focus=chrome_js('focus_new_input')
    guard=chrome_js('verify_new_input_focus') if focus.get('ok') else {'ok':False}
    if not focus.get('ok') or not guard.get('ok'):
        raise RuntimeError('誤入力後の新規行を安全に選択できません。'
                           f' target={target} / actual={wrong} / focus={str(focus)[:130]} / guard={str(guard)[:130]}。保存しません')
    native_type_time_slow(target)
    fixed=check_settled()
    lost=baseline-Counter(fixed)
    added=Counter(fixed)-baseline
    if len(fixed)==len(before)+1 and not lost and added==Counter([target]):
        log('native_time_retry_succeeded',target=target,previous=wrong,
            method='slow_keys',before_count=len(before),after_count=len(fixed))
        return target
    log('slot_integrity_diff',phase='native_slow_retry',target=target,
        before_count=len(before),after_count=len(fixed),
        removed=dict(lost),added=dict(added),original=wrong)
    raise RuntimeError(f'時刻 {target} の低速再入力でも確定しません。'
                       f' 既存時刻の消失={dict(lost)} / 追加={dict(added)}。自動保存しません')


def save_and_verify(item:dict,added:list[str],expected_final:list[str] | None = None,
                    no_reopen_verify: bool=False) -> None:
    # Only leave the editor while it is the expected video.
    assert_same_editor(item['id'])
    wait_action('continue',timeout=14)
    try:
        wait_action('editor_closed',timeout=15)
    except RuntimeError as ex:
        raise RuntimeError('「続行」後も広告編集画面が開いています。保存しません') from ex
    actual_url=chrome_url()
    m=VIDEO_RE.search(actual_url)
    if not m or m.group(1)!=item['id']:
        raise RuntimeError('保存直前に対象動画が変わりました。保存しません: '+actual_url)
    wait_action('save',timeout=14)
    log('save_button_clicked',id=item['id'])
    if no_reopen_verify:
        # Unlike reopened verification, this only confirms a successful-save UI
        # acknowledgement. On an uncertain state: stop before moving on.
        status=wait_action('save_status',timeout=25)
        if status.get('videoId')!=item['id']:
            raise RuntimeError('保存結果が別動画を指しています。次の動画へ進みません: '+str(status))
        record_saved(item['id'],ui_only=True)
        log('save_ui_confirmed',id=item['id'],inserted=len(added),
            method=('disabled_save_button' if status.get('disabled') else 'saved_toast'),
            persistent_reopen_verified=False)
        return
    time.sleep(2.0)
    # Stronger, optional persistence confirmation: reopen same video.
    log('reopening_same_video_for_save_verification',id=item['id'])
    open_manage(item)
    state={}
    for _ in range(12):
        state=chrome_js('fields')
        if state.get('ok'):
            break
        time.sleep(0.6)
    if not state.get('ok'):
        raise RuntimeError('保存後のスロット一覧を取得できません。次の動画には進みません: '+str(state)[:240])
    saved=state['fields']
    from collections import Counter
    required=Counter(expected_final if expected_final is not None else added)
    present=Counter(saved)
    missing=required-present
    unexpected=(present-required) if expected_final is not None else Counter()
    if missing or unexpected:
        raise RuntimeError(f'保存後の再確認失敗。不足={dict(missing)} / 想定外={dict(unexpected)}。次の動画へ進みません')
    record_saved(item['id'])
    log('saved_verified',id=item['id'],inserted=len(added),verified=len(saved),exact_match=expected_final is not None)


def process_video(item:dict,args, editor_open:bool=False) -> bool:
    log('video_begin',id=item['id'],title=item['title'][:70])
    if editor_open:
        wait_action('manage_opened',timeout=6)
    else:
        open_manage(item, skip_unavailable=bool(getattr(args,'skip_unavailable_midroll',False) and getattr(args,'list_batch',False)))
    try:
        # The player may report the preview's length instead of a many-hour
        # uploaded video's length. In unsaved short tests, never use it as an
        # authoritative end time unless explicitly supplied by the user.
        if editor_open and not args.save and args.slots>0 and not args.duration:
            duration=None
            log('duration_unverified_test_only',message='動画時間は保存なしテストでは制限に使いません')
        else:
            duration=sec(args.duration) if args.duration else determine_duration(item)
    except RuntimeError as ex:
        if args.save or args.slots==0:
            raise RuntimeError(str(ex)+'。本番保存前に --duration HH:MM:SS を指定してください') from ex
        duration=None
        log('duration_unknown_test_only',warning=str(ex))
    if args.slots:
        n=args.slots
    elif duration is None:
        raise RuntimeError('--slots 0 では動画の長さが必要です。--duration HH:MM:SS を指定してください')
    elif args.method=='type':
        n=max(0, ((duration-1-args.start_sec)//args.interval)+1)
    else:
        n=max(1,(duration-1)//args.interval)
    if n<1:
        raise RuntimeError('動画の終了位置より後に広告スロットを配置できません')
    if n>args.max_slots:
        raise RuntimeError(f'対象候補{n}件は上限 {args.max_slots}件を超えます。--max-slots を確認してください')
    log('planned',id=item['id'],duration=fmt(duration) if duration else '不明（テストのみ）',new=n,
        method=('native_time_input' if args.method=='type' else 'add_same_origin_arrow_0_1_2_3'),
        input_style=args.input_style,desired_step=args.interval)
    assert_same_editor(item['id'])
    if n>50 and args.method=='arrows':
        print(f'【注意】累積矢印操作は {n*(n-1)//2:,} 回になります。')
    if args.method=='type':
        from collections import Counter
        # A candidate is a requested position. With --skip-existing, previously
        # inserted positions are counted but not inserted again, enabling safe
        # continuation of an unsaved test from the next missing position.
        targets=[args.start_sec+i*args.interval for i in range(n)]
        if duration and targets[-1]>=duration:
            raise RuntimeError(f'候補の最終時刻 {targets[-1]} 秒が動画の長さ {duration} 秒以上です。'
                               '画面を変更する前に安全停止します')
        if targets[-1]>5999:
            raise RuntimeError('分:秒:フレーム形式の上限99:59を超えます。画面変更なしで停止')
        initial=field_values()
        baseline=Counter(initial)
        added=[]
        skipped=[]
        for i,target_seconds in enumerate(targets):
            assert_same_editor(item['id'])
            target=frame_time_at(target_seconds)
            current=field_values()
            if args.skip_existing and target in current:
                skipped.append(target)
                log('slot_skipped_existing',id=item['id'],progress=f'{i+1}/{n}',actual=target,
                    current_count=len(current))
                continue
            if target in current:
                raise RuntimeError(f'{target} は既存スロットにあります。重複は行いません。'
                                   ' 続きから再開する場合は --skip-existing を付けてください')
            actual=add_slot_by_native_time(target_seconds,input_style=args.input_style)
            added.append(actual)
            log('slot_verified_not_saved',id=item['id'],progress=f'{i+1}/{n}',
                method='native_time_input',input_style=args.input_style,
                actual=actual,inserted=len(added),skipped=len(skipped))
            # Permit YouTube's asynchronously rendered slot list to settle.
            time.sleep(args.settle_delay)
            if (i+1)%10==0:
                time.sleep(max(0.3,args.delay))
        assert_same_editor(item['id'])
        final=field_values()
        final_counts=Counter(final)
        required=baseline+Counter(added)
        missing=required-final_counts
        unexpected=final_counts-required
        if missing or unexpected:
            log('slot_integrity_diff',phase='final_batch',removed=dict(missing),added=dict(unexpected),
                before_count=len(initial),after_count=len(final))
            raise RuntimeError(f'連続追加後の整合性確認に失敗。既存スロット変更={dict(missing)} '
                               f'不明な追加={dict(unexpected)}。保存しません')
        log('batch_verified_not_saved',id=item['id'],targets=n,inserted=len(added),skipped=len(skipped),
            initial_count=len(initial),final_count=len(final),last_target=frame_time_at(targets[-1]))
        print(f'【連続追加の検証完了】目標{n}箇所 / 新規追加{len(added)}件 / 既存スキップ{len(skipped)}件 / '
              f'合計{len(initial)}→{len(final)}件')
        if not args.save:
            print('【保存なし】画面の「続行」「保存」は押していません。Chrome画面で位置を確認してください。')
            return False
        if not added:
            print('候補時刻は全て既存です。新しい変更がないため保存は行いません。')
            if getattr(args,'list_batch',False):
                # All requested times already exist, but we have not clicked Save.
                # Do not label the video as saved; those may be unsaved edits.
                log('already_complete_no_save',id=item['id'],slots=len(targets))
                return True
            return False
        save_and_verify(item,added,expected_final=final,
                        no_reopen_verify=args.no_reopen_verify)
        return True
    # Note: the user's button may insert at the current playhead which is not 0.
    base0=None
    calibrated_step=None
    added=[]
    for i in range(n):
        if i>args.max_arrows:
            raise RuntimeError('矢印回数上限に達しました')
        base,at,movement=add_slot_by_arrows(i,args.arrow_delay)
        if base0 is None:
            base0=base
            if frame_stamp(base)[0]>args.interval:
                print(f'【注意】挿入時刻の基準={base}（分:秒:フレーム）。先頭から配置するには動画位置を調整してください。')
        elif base!=base0:
            raise RuntimeError(f'挿入時の基準位置が変わりました。1個目={base0} / 今回={base}。'
                               ' 右矢印がプレイヘッドまで動かしている可能性があります。保存しません')
        if i==1:
            calibrated_step=movement
            print(f'【計測結果】右矢印1回={calibrated_step}秒。希望間隔={args.interval}秒。')
            if calibrated_step!=args.interval:
                print('【警告】矢印1回は希望の20秒ではありません。保存なしテストで挙動を確認してください。')
        elif i>=2 and calibrated_step is not None and movement!=calibrated_step*i:
            raise RuntimeError(f'右矢印操作が一定でありません。{i}回の実移動={movement}秒 / '
                               f'期待={calibrated_step*i}秒。保存しません')
        if duration and frame_stamp(at)[0]>=duration:
            raise RuntimeError(f'動画終了時刻を超えたため停止: {at}（分:秒:フレーム） >= {fmt(duration)}')
        added.append(at)
        log('slot_verified_not_saved',id=item['id'],progress=f'{i+1}/{n}',
            arrows=i,origin=base,actual=at,moved=movement)
        if (i+1)%25==0:time.sleep(args.delay)
    if not args.save:
        print('【テスト完了】保存していません。Chrome画面でスロット位置を確認してください。')
        return False
    if n>1 and calibrated_step != args.interval:
        raise RuntimeError(f'保存しません。矢印1回={calibrated_step}秒は希望={args.interval}秒と一致しません')
    if base0 is not None and frame_stamp(base0)[0]>args.interval and not args.allow_offset_base:
        raise RuntimeError(f'最初の挿入位置が {base0} なので自動保存を拒否しました。'
                           '先頭から配置する場合は、挿入位置を直してください')
    save_and_verify(item,added,expected_final=field_values(),
                    no_reopen_verify=args.no_reopen_verify)
    return True


def cli():
    p=argparse.ArgumentParser(description='通常Chromeを利用するYouTube Studio広告スロット一括操作 v4.8（macOS）')
    p.add_argument('--videos',type=int,default=1,help='動画一覧の先頭から何本処理するか。初期値1')
    p.add_argument('--video-from',type=int,default=1,help='動画一覧での開始番号（1始まり）')
    p.add_argument('--video-to',type=int,default=None,help='動画一覧の終了番号（含む）。--videosとの併用不可')
    p.add_argument('--dom-batch-confirmed',action='store_true',
                   help='DOM入力で一覧から保存する実験機能を明示的に許可（まず1本で永続化を検証）')
    p.add_argument('--no-reopen-verify',action='store_true',
                   help='保存後に同じ動画を再訪しない。画面上の保存完了のみ確認する（完全な永続照合は省略）')
    p.add_argument('--list-batch',action='store_true',help='動画一覧→各動画の追加→保存確認→元の一覧へ戻る処理')
    p.add_argument('--skip-unavailable-midroll',action='store_true',
                   help='一覧処理中、8分未満の動画や管理ボタンが表示されない動画を編集せず記録して次へ（明示指定時のみ）')
    p.add_argument('--list-preview',action='store_true',help='動画一覧で処理予定順序のみ確認（変更・保存しない）')
    p.add_argument('--pages',type=int,default=1,help='取得する動画一覧ページ数。初期値1')
    p.add_argument('--interval',type=int,default=20,help='広告間隔秒。初期値20')
    p.add_argument('--method',choices=['arrows','type'],default='type',
                   help='arrows=従来の矢印移動、type=新画面の時刻欄へ実際のキーボード入力（実験機能）')
    p.add_argument('--input-style',choices=['keys','paste','dom'],default='keys',
                   help='type入力方式: keys=従来の実キー入力、paste=macOSの貼り付け、dom=ブラウザ内input/change（全長テスト可／自動保存は明示的許可が必要）')
    p.add_argument('--start-sec',type=int,default=20,
                   help='--method type の最初の広告位置（秒）。初期値20秒')
    p.add_argument('--skip-existing',action='store_true',
                   help='指定時刻の広告が既にある場合は重複せずスキップ（途中再開用）')
    p.add_argument('--slots',type=int,default=3,help='動画ごとの最大追加候補。初期値3、0で動画終了まで')
    p.add_argument('--save',action='store_true',help='「続行」→「保存」まで自動。未指定なら保存なし')
    p.add_argument('--include-done',action='store_true',help='以前の保存確認済み動画も処理')
    p.add_argument('--delay',type=float,default=0.6,help='10件ごとの待機秒')
    p.add_argument('--settle-delay',type=float,default=0.8,help='追加成功後、次の広告行へ進む前の安定待ち秒（初期0.8）')
    p.add_argument('--duration',type=str,default=None,help='動画の正確な時間（例 14:25:11）。画面から取得できない場合に指定')
    p.add_argument('--arrow-delay',type=float,default=0.12,help='右矢印キー1回の後の待機秒')
    p.add_argument('--max-arrows',type=int,default=50,help='1スロットあたりの矢印最大回数。初期値50')
    p.add_argument('--max-slots',type=int,default=60,help='動画1本のスロット追加安全上限。初期値60')
    p.add_argument('--allow-offset-base',action='store_true',help='開始位置が先頭以外でも保存を許可（要注意）')
    p.add_argument('--current-editor',action='store_true',help='Chromeで開いているミッドロール編集画面をそのまま処理（一覧を開き直さない）')
    p.add_argument('--inspect-editor',action='store_true',help='現在の広告編集画面を読み取るだけ。追加・保存しない')
    p.add_argument('--test-manage-only',action='store_true',help='表示中の収益化画面でミッドロール確認ボタンだけクリックして終了（追加・保存なし）')
    return p.parse_args()


def main()->int:
    args=cli()
    if args.video_to is not None and args.videos != 1:
        print('--video-to と --videos を同時指定できません。');return 2
    last_position=(args.video_to if args.video_to is not None else
                   args.video_from+args.videos-1)
    chosen_count=last_position-args.video_from+1
    if not (1<=args.video_from<=last_position<=1000):
        print('範囲指定が不正です。--video-from 2 --video-to 4 のように指定');return 2
    if (args.video_from!=1 or args.video_to is not None) and not (args.list_batch or args.list_preview):
        print('範囲指定は --list-preview / --list-batch 専用です。');return 2
    # DOM input succeeded for 10 positions in the user's editor, but no saved
    # persistence check has yet been reported. Protect the current unsaved
    # editor while permitting larger tests. Cross-video saving requires an
    # explicit opt-in and should start with exactly one video.
    if args.dom_batch_confirmed and not (args.input_style=='dom' and args.list_batch and args.save):
        print('--dom-batch-confirmed は DOM方式の --list-batch --save 専用です。')
        return 2
    if args.input_style=='dom':
        if args.method!='type':
            print('DOM入力は --method type 専用です。');return 2
        if args.max_slots>180:
            print('DOM入力の安全上限は1動画180候補です。--max-slots 180 以下にしてください。');return 2
        if args.current_editor:
            if args.save:
                print('DOM入力の現在画面テストは自動保存しません。画面で確認後、手動保存してください。');return 2
        elif args.list_batch:
            if not args.save or not args.dom_batch_confirmed:
                print('一覧のDOM自動保存には --save --dom-batch-confirmed を併用してください。まず1動画で保存後の確認を行ってください。');return 2
        elif not args.list_preview:
            print('DOM入力には --current-editor または --list-batch を指定してください。');return 2
    if args.skip_unavailable_midroll and not (args.list_batch or args.list_preview):
        print('--skip-unavailable-midroll は --list-batch / --list-preview 専用です。');return 2
    if args.no_reopen_verify and not args.list_batch:
        print('--no-reopen-verify は --list-batch 専用です。');return 2
    if platform.system()!='Darwin':
        print('macOS専用です（通常Chrome + Apple Events + System Events）。');return 2
    if (args.list_batch and args.current_editor) or (args.list_preview and args.current_editor):
        print('--list-batch/--list-preview と --current-editor は同時には使えません。');return 2
    if args.list_batch and args.method!='type':
        print('--list-batch は動作確認済みの --method type のみ対応します。');return 2
    if args.list_batch and not args.save and not args.list_preview:
        print('一覧からの連続処理には --save を指定してください。事前確認は --list-preview で可能です。');return 2
    if args.list_batch and chosen_count>1 and args.duration:
        print('複数動画に共通の --duration を適用するのは危険なため禁止しています。各動画の長さを自動確認します。');return 2
    if args.list_batch:
        args.skip_existing=True
    if args.duration and (sec(args.duration) is None or sec(args.duration)<480):
        print('--duration は正しい HH:MM:SS（8分以上）で指定してください。');return 2
    if not(1<=args.videos<=1000 and 1<=args.pages<=100 and 1<=args.interval<=3600 and
           args.slots>=0 and 0<=args.start_sec<=5999 and 0<=args.delay<=20 and 0.2<=args.settle_delay<=10 and 0.02<=args.arrow_delay<=2 and
           1<=args.max_arrows<=10000 and 1<=args.max_slots<=10000):
        print('パラメータが範囲外です。');return 2
    if not args.save and chosen_count!=1 and not args.list_preview:
        print('テストモードは1本のみです。複数動画を処理する場合は --save または --list-preview を指定。');return 2
    if args.skip_existing and args.method!='type':
        print('--skip-existing は --method type 専用です。');return 2
    if args.save and args.slots==0 and args.max_arrows<100:
        print('【注意】全長一括モードには矢印回数の上限値を明示する必要があります。')
    if args.inspect_editor:
        try:
            activate_chrome()
            print('広告編集画面を診断します（追加・保存なし）。')
            path=write_diagnostic('editor_inspect_only')
            print('診断ファイル:',path)
            status=chrome_js('fields')
            vals=status.get('fields',[])
            scan=status.get('scan') or {}
            print('判定:', 'OK（入力欄を正常に検出）' if status.get('ok') else 'NG')
            print('構造:',status.get('source'),'／ 広告行:',scan.get('rows'),
                  '／ 時刻取得:',len(vals),'／ 検出失敗:',len((scan.get('scan') or {}).get('bad',[])))
            if vals:
                print('先頭5件:',', '.join(vals[:5]))
                print('末尾5件:',', '.join(vals[-5:]))
            if status.get('problem'):
                print('問題:',status['problem'])
            if status.get('ok') and len(vals)>=50:
                print('【注意】既存スロットが50件以上あります。密集しすぎていないか手動で確認してください。')
                print('新たな挿入は必要な場合のみ、まず保存なしで1件テストしてください。')
            return 0 if status.get('ok') else 1
        except Exception as ex:
            print('診断できませんでした:',ex)
            return 1
    if args.current_editor and args.save and not args.duration:
        print('現在の編集画面を自動保存するには --duration HH:MM:SS を指定してください。')
        return 2
    if args.current_editor:
        try:
            activate_chrome()
            url=chrome_url()
            m=VIDEO_RE.search(url)
            if not m:
                raise RuntimeError('Chromeの現在のタブがYouTube Studioの動画ページではありません: '+url)
            state=chrome_js('manage_opened')
            if not state.get('ok'):
                raise RuntimeError('「広告スロットを挿入」画面が開いていません。管理画面を開いてください')
            item={'id':m.group(1),'title':'現在開いている動画','duration':None,'url':url}
            print(f'【現在の編集画面】動画ID={item["id"]} / 追加候補={args.slots or "動画全長"} / 保存={args.save}')
            if args.method=='type':
                print(f'直接入力: {args.start_sec}秒開始、{args.interval}秒間隔。時刻は「分:秒:フレーム」です。')
                if args.skip_existing: print('途中再開: すでにある指定時刻は重複せずスキップします。')
            else:
                print('分:秒:フレーム形式を使用。1個目=挿入のみ、2個目=右矢印1回、3個目=2回…')
            if input('実行する場合は半角 YES: ').strip()!='YES':
                return 0
            process_video(item,args,editor_open=True)
            return 0
        except KeyboardInterrupt:
            print('中断。Chrome上の未保存編集を確認してください。')
            return 130
        except Exception as ex:
            log('error',error=str(ex))
            print('【安全停止】',ex)
            write_diagnostic('current_editor_error')
            print('保存していません。Chromeは閉じず、既存スロットと未保存の追加分を目視してください。')
            return 1
    if args.test_manage_only:
        print('=== 管理ボタンだけテスト（広告追加・保存はしません）===')
        try:
            activate_chrome()
            url=chrome_url()
            if not re.search(r'^https://studio\.youtube\.com/video/[\w-]{11}/(?:monetization|earn)(?:/|$)',url):
                raise RuntimeError('先にChromeで対象動画の「収益化」画面を開いてください: '+url)
            clicked=chrome_js('click_manage')
            if not clicked.get('ok'):
                path=write_diagnostic('button_test_not_found')
                raise RuntimeError(f'確認ボタンを押せません: {clicked} / 診断: {path}')
            print('クリック対象:',clicked.get('text'), '/ HTML要素:',clicked.get('clickedTag'))
            try:
                opened=wait_action('manage_opened',timeout=15)
            except RuntimeError as ex:
                path=write_diagnostic('button_test_editor_not_detected')
                raise RuntimeError('ボタンをクリックしましたが、編集画面の「広告の挿入」を確認できません: '+str(ex)+' / 診断: '+path) from ex
            print('【成功】ミッドロールの管理画面が開きました。広告追加・保存はしていません。')
            print('検出した操作:',opened.get('button'))
            return 0
        except Exception as ex:
            print('【安全停止】',ex)
            return 1
    print('=== 通常Chrome内のYouTube Studioを利用（Playwrightなし）===')
    print(f'動画: 一覧{args.video_from}〜{last_position}本目 / 一覧ページ: {args.pages} / 方式: {args.method} / 目標間隔: {args.interval}秒 / スロット候補: {args.slots or "全長"} / 保存: {args.save}')
    print('ログインはChromeで手動で済ませてください。ログイン画面では実行しません。')
    print('Macの操作権限が必要です。実行中はChrome/キーボードを触らないでください。')
    try:
        activate_chrome()
        health=chrome_js('health')
        if not health.get('ok'):
            raise RuntimeError('ChromeにYouTube Studioの「コンテンツ → 動画」一覧を表示してください')
        list_url=chrome_url()
        if not is_listing_url(list_url):
            raise RuntimeError('最初にChromeでYouTube Studioの「コンテンツ → 動画」の一覧を表示してください: '+list_url)
        print('\nChromeの動画一覧URL:',list_url)
        if input('一覧の並び順を確認して Enter / 中止 q: ').strip().lower()=='q':return 0
        items=collect_videos(args.pages)
        if (args.list_batch or args.list_preview) and len(items)<last_position:
            return_to_listing(list_url)
            raise RuntimeError(f'動画一覧から{len(items)}本しか検出できません。終了位置は{last_position}本目です。--pages の値を増やすか、一覧の表示を確認してください')
        if args.list_batch or args.list_preview:
            # Never shift the selected range because of previous completion data.
            items=[{**x,'list_position':idx} for idx,x in enumerate(items,1)
                   if args.video_from<=idx<=last_position]
        else:
            done=saved_ids() if not args.include_done else set()
            items=[x for x in items if x['id'] not in done][:args.videos]
        if not items:
            print('動画一覧を取得できませんでした。Chrome画面・機能の許可を確認してください。');return 1
        if args.list_batch or args.list_preview:
            return_to_listing(list_url)
        print(f'\n処理予定（現在の一覧の{args.video_from}〜{last_position}本目）:')
        prior_done=saved_ids() if not args.include_done else set()
        for i,it in enumerate(items,1):
            mark=' 【保存確認済み・スキップ】' if it['id'] in prior_done else ''
            short_note=' 【8分未満・スキップ候補】' if it.get('duration') and it['duration']<480 else ''
            print(f'  {it.get("list_position",i)}. {it["title"][:70]} / {it["id"]} / ページ {it.get("list_page",1)} / 動画時間 {fmt(it["duration"]) if it.get("duration") else "動画画面で確認"}{short_note}{mark}')
        if args.list_preview:
            print('【一覧プレビュー完了】変更・追加・保存はしていません。');return 0
        print('\n既存スロットは削除しません。')
        if args.no_reopen_verify:
            print('【次動画優先】保存完了のUI確認後に一覧へ移ります。同動画の再訪・保存内容の永続照合は行いません。')
        else:
            print('保存後、同じ動画を再訪して全時刻を確認してから一覧に戻ります。')
        if input('実行するには半角 YES: ').strip()!='YES':
            print('中止しました。');return 0
        selected_ids=[x['id'] for x in items]
        if len(selected_ids)!=len(set(selected_ids)):
            raise RuntimeError('一覧から同じ動画IDが複数回取得されました。処理を開始しません')
        successes=0
        unavailable_skips=0
        short_skips=0
        last_completed_id=None
        for i,item in enumerate(items,1):
            if item['id']==last_completed_id:
                raise RuntimeError('前回と同じ動画を次の対象として検出したため停止: '+item['id'])
            print(f'\n----- {i}/{len(items)} -----')
            if args.list_batch:
                if item['id'] in prior_done:
                    log('video_skip_done',id=item['id'],order=i)
                    print('【スキップ】過去に保存検証済みの動画です。')
                    continue
                # A video shorter than 8 minutes cannot receive mid-rolls.
                # This is based on the displayed listing duration; opt-in only.
                if args.skip_unavailable_midroll and item.get('duration') is not None and 0<item['duration']<480:
                    log('video_skipped_too_short', id=item['id'],order=i, list_position=item.get('list_position'),
                        duration=fmt(item['duration']),source='video_listing',edited=False,saved=False)
                    print(f'【スキップ】8分未満（一覧の表示時間={fmt(item["duration"])}）: {item["id"]}')
                    short_skips+=1
                    last_completed_id=item['id']
                    continue
                # Must be present in the current list page before navigating.
                open_list_page_for_item(list_url,item)
            try:
                processed=process_video(item,args)
            except MidrollUnavailable as ex:
                # The opt-in path never clicks the checkbox or saves.
                if not (args.list_batch and args.skip_unavailable_midroll):
                    raise
                actual=chrome_url()
                match=VIDEO_RE.search(actual)
                if not match or match.group(1)!=item['id']:
                    raise RuntimeError(f'スキップ時に別動画へ移動しています: {actual}') from ex
                log('video_skipped_no_midroll_control',id=item['id'],order=i,
                    list_position=item.get('list_position'),reason=ex.reason,
                    diagnostic=ex.diagnostic_path,edited=False,saved=False)
                print(f'【スキップ】管理ボタンなし: {item["id"]}。理由は未確定。診断={ex.diagnostic_path}')
                return_to_listing(list_url,expected_from_video=item['id'])
                unavailable_skips+=1
                last_completed_id=item['id']
                continue
            if not processed:
                break
            successes+=1
            if args.list_batch:
                # For --no-reopen-verify, this is the next navigation after save.
                # For strong verify, the same editor was reopened intentionally.
                return_to_listing(list_url,expected_from_video=item['id'])
                log('video_cycle_completed',id=item['id'],order=i,total=len(items),
                    list_position=item.get('list_position',i))
                last_completed_id=item['id']
                if i<len(items):
                    next_item=items[i]
                    log('next_video_queued',id=next_item['id'],list_position=next_item.get('list_position',i+1))
        print(f'\n処理終了。保存確認/配置確認: {successes}本。短尺スキップ: {short_skips}本。管理ボタンなしスキップ: {unavailable_skips}本。記録: {LOG}')
        return 0
    except KeyboardInterrupt:
        log('stopped',message='Ctrl+C。未保存データはChromeで手動確認')
        print('中止しました。Chromeを閉じずに確認してください。')
        return 130
    except Exception as ex:
        log('error',error=str(ex))
        print('\n【安全停止】',ex)
        print('Chromeは閉じていません。現在の動画を確認し、未保存の編集がある場合は手動で判断してください。')
        print('※Chromeメニュー「表示 → 開発/Developer → Apple EventsからのJavaScriptを許可」を確認。')
        return 1


if __name__=='__main__':
    sys.exit(main())
