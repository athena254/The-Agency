import fs from 'node:fs'
const r=JSON.parse(fs.readFileSync('C:/Users/PC/The-Agency/reports/ui-audit/audit-raw.json','utf8'))
console.log('hasToken',r.hasToken,'surfaces',r.surfaces.length)
for(const s of r.surfaces){
  console.log('\n===== '+s.label+' =====')
  if(s.error) console.log('ERR',s.error)
  if(s.title!==undefined) console.log('title:',s.title,'| h1:',JSON.stringify(s.h1),'| viewport meta:',s.metaViewport,'| desc:',(s.metaDesc||'').slice(0,80))
  if(s.innerWidth) console.log(`width ${s.innerWidth} scrollW ${s.scrollWidth} bodyScrollW ${s.bodyScrollWidth} overflowEls=${(s.overflowEls||[]).length}`, (s.overflowEls||[]).slice(0,5))
  if(s.storageKeys) console.log('storage keys:',JSON.stringify(s.storageKeys))
  if(s.noLabelBtns?.length) console.log('NO-LABEL BUTTONS:',s.noLabelBtns.length, JSON.stringify(s.noLabelBtns.slice(0,6)))
  if(s.inputs) console.log('inputs:',JSON.stringify(s.inputs.slice(0,12)))
  if(s.focusSeq) console.log('focus:',s.focusSeq)
  if(s.before||s.btnDisabled!==undefined||s.lockText) console.log('composer/observe:',JSON.stringify({before:s.before,btnDisabled:s.btnDisabled,btnText:s.btnText,workspaceHidden:s.workspaceHidden,threadCount:s.threadCount,threadsNote:s.threadsNote,lockText:s.lockText,sessionDetail:s.sessionDetail,capMode:s.capMode,capReady:s.capReady,status:s.status,url:s.url}))
  if(s.contrast){ const low=s.contrast.filter(c=>c.ratio<4.5); if(low.length) console.log('CONTRAST <4.5:',JSON.stringify(low.slice(0,10))); else console.log('contrast all sampled >=4.5, min='+Math.min(...s.contrast.map(c=>c.ratio))) }
  if(s.text) console.log('TEXT>>>\n'+s.text.slice(0,1800)+'\n<<<')
}
console.log('\n\n=== CONSOLE/BAD ===')
for(const [k,v] of Object.entries(r.badResponses)) console.log(k, JSON.stringify([...new Set(v)].slice(0,20)))
for(const [k,v] of Object.entries(r.console)) console.log(k, JSON.stringify([...new Set(v)].slice(0,10)))
