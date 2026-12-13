// Pass 2: SPA-navigation unlock for MC (no reload -> token persists), pilot thread select (GET only, no send)
import fs from 'node:fs'
import path from 'node:path'
import { createRequire } from 'node:module'
const require = createRequire(import.meta.url)
const { chromium } = require('C:/Users/PC/The-Agency/gui/node_modules/@playwright/test')
const OUT='C:/Users/PC/The-Agency/reports/ui-audit'
const token=fs.readFileSync('C:/Users/PC/AppData/Local/Temp/agency-ux-data/owner.token','utf8').trim()
const out={bad:{},console:{},surfaces:[]}
const safe=u=>{try{const x=new URL(u);return x.origin+x.pathname}catch{return String(u).slice(0,100)}}
function wire(p,l){out.bad[l]=[];out.console[l]=[];p.on('response',r=>{if(r.status()>=400)out.bad[l].push(`${r.status()} ${r.request().method()} ${safe(r.url())}`)});p.on('console',m=>{if(m.type()==='error')out.console[l].push(m.text().slice(0,250))});p.on('pageerror',e=>out.console[l].push('pageerror '+String(e).slice(0,250)))}
async function snap(p,n,full=false){await p.screenshot({path:path.join(OUT,n),fullPage:full}).catch(()=>{})}
async function text(p){return (await p.evaluate(()=>document.body.innerText)).replace(/\n{3,}/g,'\n\n').slice(0,5000)}
const browser=await chromium.launch({headless:true})
try{
  // PILOT: select first thread (read-only), type, observe send enable, do NOT submit
  {
    const ctx=await browser.newContext({viewport:{width:1280,height:900}}); const p=await ctx.newPage(); wire(p,'pilot-pass2')
    await p.goto('http://127.0.0.1:47110/pilot',{waitUntil:'networkidle',timeout:30000}).catch(()=>{})
    await p.fill('#pilot-token-input',token); await p.click('#pilot-unlock-button'); await p.waitForTimeout(2500)
    const firstBtn = await p.evaluate(()=>{
      const items=[...document.querySelectorAll('#pilot-thread-list > *')]
      const info=items.slice(0,5).map(el=>({tag:el.tagName,cls:el.className,buttons:el.querySelectorAll('button').length,text:(el.innerText||'').trim().slice(0,80)}))
      const b=document.querySelector('#pilot-thread-list button')
      return {info,firstButtonText:b?(b.innerText||b.getAttribute('aria-label')||'').slice(0,80):null}
    })
    out.surfaces.push({label:'pilot-thread-list-items',...firstBtn})
    await p.locator('#pilot-thread-list button').first().click().catch(e=>out.surfaces.push({label:'pilot-thread-click-error',error:String(e).slice(0,200)}))
    await p.waitForTimeout(2500)
    await snap(p,'06-pilot-thread-selected.png',true)
    const after=await p.evaluate(()=>({
      threadNote:document.querySelector('#pilot-thread-note')?.innerText,
      heading:document.querySelector('#pilot-thread-heading')?.innerText,
      msgCount:document.querySelectorAll('#pilot-messages > *').length,
      messagesText:(document.querySelector('#pilot-messages')?.innerText||'').slice(0,1200),
      sendDisabledBeforeTyping:document.querySelector('#pilot-send-task')?.disabled,
      calcDisabled:document.querySelector('#pilot-calculator-submit')?.disabled,
      storage:{local:Object.keys(localStorage),session:Object.keys(sessionStorage)}
    }))
    out.surfaces.push({label:'pilot-after-thread-select',...after})
    await p.fill('#pilot-message-input','audit probe — not submitted').catch(()=>{})
    await p.waitForTimeout(500)
    out.surfaces.push({label:'pilot-composer-after-thread+typing-NOT-SENT', sendDisabled: await p.evaluate(()=>document.querySelector('#pilot-send-task')?.disabled), sendText: await p.evaluate(()=>document.querySelector('#pilot-send-task')?.innerText)})
    await snap(p,'07-pilot-composer-with-thread-not-sent.png')
    await p.fill('#pilot-message-input','').catch(()=>{})
    // wrong-token behaviour would lock — skip (would disturb); instead test Lock button clears (local only)
    // do NOT click lock here to keep session; skip mutating UI state beyond reads
    await ctx.close()
  }
  // MC 47110: unlock in Settings, then SPA click nav (no reload)
  {
    const ctx=await browser.newContext({viewport:{width:1280,height:900}}); const p=await ctx.newPage(); wire(p,'mc47110-pass2-unlocked-spa')
    await p.goto('http://127.0.0.1:47110/mission-control/settings',{waitUntil:'domcontentloaded',timeout:30000}); await p.waitForTimeout(1800)
    await p.fill('#mc-owner-token',token); await p.locator('button[type="submit"]').first().click(); await p.waitForTimeout(3500)
    out.surfaces.push({label:'mc-after-save-settings', text:(await text(p)).slice(0,2500)})
    const routes=[['dashboard','/mission-control/'],['ide','/mission-control/ide'],['agents','/mission-control/agents'],['tasks','/mission-control/tasks'],['threads','/mission-control/threads'],['memories','/mission-control/memories'],['evidence','/mission-control/evidence'],['skills','/mission-control/skills'],['lattice','/mission-control/lattice'],['forge','/mission-control/forge'],['observability','/mission-control/observability'],['calendar','/mission-control/calendar'],['coding','/mission-control/coding']]
    for(const [name,href] of routes){
      const link=p.locator(`nav a[href="${href}"]`).first()
      if(await link.count()===0){ out.surfaces.push({label:'mc-spa-nav-missing-'+name}); continue }
      await link.click().catch(()=>{})
      await p.waitForTimeout(2600)
      const t=await text(p)
      await snap(p,`mc47110-unlockedSPA-${name}-desktop.png`)
      out.surfaces.push({label:'mc-unlockedSPA-'+name, url:p.url(), hasNoToken:t.includes('NO OWNER TOKEN'), firstLines:t.split('\n').slice(0,90).join('\n')})
    }
    // reload loses token?
    await p.reload({waitUntil:'domcontentloaded'}).catch(()=>{}); await p.waitForTimeout(2000)
    const rt=await text(p)
    out.surfaces.push({label:'mc-after-reload-token-check', hasNoToken:rt.includes('NO OWNER TOKEN'), snippet:rt.slice(0,1200)})
    await snap(p,'mc47110-after-reload-locked.png')
    await ctx.close()
  }
  // MC 47110 LOCKED IDE typing probe (no send click)
  {
    const ctx=await browser.newContext({viewport:{width:1280,height:900}}); const p=await ctx.newPage(); wire(p,'mc47110-locked-ide-probe')
    await p.goto('http://127.0.0.1:47110/mission-control/ide',{waitUntil:'domcontentloaded',timeout:30000}); await p.waitForTimeout(1800)
    const before=await p.evaluate(()=>({taDisabled:document.querySelector('#mc-ide-input')?.disabled, sendDisabled:[...document.querySelectorAll('button')].find(b=>(b.innerText||'').includes('Send'))?.disabled}))
    await p.fill('#mc-ide-input','audit probe — not submitted').catch(()=>{}); await p.waitForTimeout(600)
    const after=await p.evaluate(()=>({taDisabled:document.querySelector('#mc-ide-input')?.disabled, sendBtns:[...document.querySelectorAll('button')].filter(b=>(b.innerText||'').includes('Send')).map(b=>({text:b.innerText.trim(),disabled:b.disabled,aria:b.getAttribute('aria-label')}))}))
    out.surfaces.push({label:'mc-locked-ide-typing-NOT-SENT',before,after})
    await snap(p,'mc47110-locked-ide-typed-not-sent.png')
    await ctx.close()
  }
} finally { await browser.close().catch(()=>{}) }
fs.writeFileSync(path.join(OUT,'audit2-raw.json'),JSON.stringify(out,null,2))
console.log('DONE2')
for(const s of out.surfaces){ console.log('\n=== '+s.label+' ==='); console.log(JSON.stringify(s).slice(0,2600)) }
console.log('\nBAD',JSON.stringify(out.bad)); console.log('CONSOLE',JSON.stringify(out.console))
