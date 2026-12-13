// Live UI audit — non-mutating. Token read locally only, never logged/written.
import fs from 'node:fs'
import path from 'node:path'
import { createRequire } from 'node:module'
const require = createRequire(import.meta.url)
const pw = require('C:/Users/PC/The-Agency/gui/node_modules/@playwright/test')
const chromium = pw.chromium
const OUT = 'C:/Users/PC/The-Agency/reports/ui-audit'
const TOKEN_PATH = 'C:/Users/PC/AppData/Local/Temp/agency-ux-data/owner.token'
let token = ''
try { token = fs.readFileSync(TOKEN_PATH, 'utf8').trim() } catch { token = '' }
const hasToken = token.length > 0
const results = { hasToken, surfaces: [], console: {}, badResponses: {} }
function safeUrl(u){ try{ const x=new URL(u); return x.origin+x.pathname }catch{ return String(u).slice(0,120)} }
async function dump(page, label){
  const data = await page.evaluate(() => {
    const txt = (document.body?.innerText||'').replace(/\n{3,}/g,'\n\n').slice(0,6000)
    const btns = [...document.querySelectorAll('button')].slice(0,120).map(b=>({
      text:(b.innerText||'').trim().slice(0,60), aria:b.getAttribute('aria-label'), disabled:b.disabled,
      id:b.id||undefined, cls:(b.className||'').toString().slice(0,60)}))
    const inputs = [...document.querySelectorAll('input,textarea,select')].slice(0,60).map(i=>({
      tag:i.tagName, id:i.id||undefined, type:i.type||undefined,
      aria:i.getAttribute('aria-label'), placeholder:(i.placeholder||'').slice(0,50),
      disabled:i.disabled, labelled: i.id ? !!document.querySelector(`label[for="${i.id}"]`) : !!i.getAttribute('aria-label')||!!i.getAttribute('aria-labelledby')}))
    const noLabelBtns = btns.filter(b=>!b.text && !b.aria)
    const overflowEls = []
    const vw = document.documentElement.clientWidth
    for (const el of document.querySelectorAll('body *')){
      const r = el.getBoundingClientRect()
      if (r.width>0 && r.right > vw+2 && r.left < vw) overflowEls.push(`${el.tagName}.${(el.className||'').toString().slice(0,50)} right=${Math.round(r.right)} w=${Math.round(r.width)}`)
      if (overflowEls.length>=20) break
    }
    return { title:document.title, lang:document.documentElement.lang,
      metaViewport: !!document.querySelector('meta[name="viewport"]'),
      metaDesc: document.querySelector('meta[name="description"]')?.content||null,
      url: location.href, h1:[...document.querySelectorAll('h1')].map(e=>e.innerText.trim().slice(0,120)),
      text: txt, buttons: btns, noLabelBtns, inputs,
      innerWidth: vw, scrollWidth: document.documentElement.scrollWidth, bodyScrollWidth: document.body.scrollWidth,
      overflowEls,
      storageKeys: {local:Object.keys(localStorage), session:Object.keys(sessionStorage)},
      // contrast samples: computed fg/bg for visible text nodes' elements (first 40 unique pairs)
    }
  }).catch(e=>({error:String(e)}))
  // contrast helper
  let contrast=[]
  try{
    contrast = await page.evaluate(() => {
      function parse(c){ const m=c.match(/rgba?\(([^)]+)\)/); if(!m) return null; const p=m[1].split(',').map(Number); return {r:p[0],g:p[1],b:p[2],a:p[3]===undefined?1:p[3]} }
      function lum({r,g,b}){ const f=v=>{v/=255; return v<=0.03928?v/12.92:Math.pow((v+0.055)/1.055,2.4)}; return 0.2126*f(r)+0.7152*f(g)+0.0722*f(b)}
      function bgOf(el){ let n=el; while(n){ const c=parse(getComputedStyle(n).backgroundColor); if(c&&c.a>0.05) return c; n=n.parentElement } return {r:10,g:13,b:18,a:1} }
      const seen=new Set(), out=[]
      for(const el of document.querySelectorAll('body *')){
        if(out.length>=25) break
        const t=[...el.childNodes].some(n=>n.nodeType===3 && n.textContent.trim())
        if(!t) continue
        const cs=getComputedStyle(el), fg=parse(cs.color), bg=bgOf(el)
        if(!fg) continue
        const key=`${cs.color}|${bg.r},${bg.g},${bg.b}|${cs.fontSize}`
        if(seen.has(key)) continue; seen.add(key)
        const L1=lum(fg),L2=lum(bg), ratio=(Math.max(L1,L2)+0.05)/(Math.min(L1,L2)+0.05)
        out.push({text:(el.innerText||'').trim().slice(0,50), fg:cs.color, bg:`rgb(${bg.r},${bg.g},${bg.b})`, size:cs.fontSize, ratio:Math.round(ratio*100)/100})
      }
      return out
    })
  }catch{}
  return {...data,label,contrast}
}
async function wire(page,label){
  results.console[label]=[]; results.badResponses[label]=[]
  page.on('console',m=>{ if(['error','warning'].includes(m.type())) results.console[label].push(`[${m.type()}] ${m.text().slice(0,300)} @ ${safeUrl(m.location().url||'')}`) })
  page.on('pageerror',e=>results.console[label].push(`[pageerror] ${String(e).slice(0,300)}`))
  page.on('requestfailed',r=>results.badResponses[label].push(`FAILED ${r.method()} ${safeUrl(r.url())} ${r.failure()?.errorText||''}`))
  page.on('response',r=>{ const s=r.status(); if(s>=400) results.badResponses[label].push(`${s} ${r.request().method()} ${safeUrl(r.url())}`) })
}
async function shot(page,name,full=false){ await page.screenshot({path:path.join(OUT,name), fullPage:full}).catch(()=>{}) }
async function tabWalk(page,n=8){
  const seq=[]
  for(let i=0;i<n;i++){ await page.keyboard.press('Tab'); await page.waitForTimeout(120)
    seq.push(await page.evaluate(()=>{ const a=document.activeElement; if(!a||a===document.body) return 'body/none'
      const cs=getComputedStyle(a); return `${a.tagName}#${a.id||''} "${(a.getAttribute('aria-label')||a.innerText||a.placeholder||'').trim().slice(0,40)}" outline=${cs.outlineStyle} ${cs.outlineWidth} ${cs.outlineColor} shadow=${cs.boxShadow!=='none'}` }).catch(()=> '?')) }
  return seq
}

const browser = await chromium.launch({headless:true})
try{
  // ---- PILOT desktop locked ----
  {
    const ctx = await browser.newContext({viewport:{width:1280,height:900}})
    const page = await ctx.newPage(); await wire(page,'pilot-47110-desktop-locked')
    await page.goto('http://127.0.0.1:47110/pilot',{waitUntil:'networkidle',timeout:30000}).catch(e=>results.badResponses['pilot-47110-desktop-locked'].push('goto:'+e.message.slice(0,150)))
    await page.waitForTimeout(1500); await shot(page,'01-pilot-locked-desktop.png',true)
    const d = await dump(page,'pilot-47110-desktop-locked'); d.focusSeq = await tabWalk(page,6); results.surfaces.push(d)
    // unlock (non-mutating reads only)
    if(hasToken){
      await page.fill('#pilot-token-input', token).catch(()=>{})
      await page.waitForTimeout(300)
      await shot(page,'02-pilot-token-entered-masked.png')
      await page.click('#pilot-unlock-button').catch(()=>{})
      await page.waitForTimeout(3500)
      await shot(page,'03-pilot-unlocked-desktop.png',true)
      const du = await dump(page,'pilot-47110-desktop-unlocked'); results.surfaces.push(du)
      // observe composer disabled/enabled without sending: type, observe, clear
      const typed = await page.evaluate(()=>{
        const ta=document.querySelector('#pilot-message-input'); const btn=document.querySelector('#pilot-send-task')
        if(!ta) return {found:false}
        const before={taDisabled:ta.disabled, btnDisabled:btn?.disabled}
        ta.focus(); document.execCommand?.('selectAll',false,null)
        return {before, workspaceHidden:document.querySelector('#pilot-workspace')?.hidden,
          threadCount:document.querySelectorAll('#pilot-thread-list > *').length,
          threadsNote:document.querySelector('#pilot-threads-note')?.innerText,
          lockText:document.querySelector('#pilot-lock-state')?.innerText,
          sessionDetail:document.querySelector('#pilot-session-detail')?.innerText?.slice(0,200),
          capMode:document.querySelector('#pilot-cap-mode')?.innerText, capReady:document.querySelector('#pilot-cap-ready')?.innerText}
      }).catch(e=>({error:String(e)}))
      results.surfaces.push({label:'pilot-unlocked-observe-composer', ...typed})
      if(await page.locator('#pilot-message-input').count()){
        await page.fill('#pilot-message-input','audit probe — not submitted').catch(()=>{})
        await page.waitForTimeout(600)
        const after = await page.evaluate(()=>({btnDisabled:document.querySelector('#pilot-send-task')?.disabled, btnText:document.querySelector('#pilot-send-task')?.innerText, taValLen:document.querySelector('#pilot-message-input')?.value.length})).catch(()=>({}))
        results.surfaces.push({label:'pilot-composer-after-typing-NOT-SENT', ...after})
        await shot(page,'04-pilot-composer-typed-not-sent.png')
        await page.fill('#pilot-message-input','').catch(()=>{})
      }
    }
    await ctx.close()
  }
  // ---- PILOT mobile locked ----
  {
    const ctx = await browser.newContext({viewport:{width:390,height:844}, isMobile:true, hasTouch:true})
    const page = await ctx.newPage(); await wire(page,'pilot-47110-mobile390-locked')
    await page.goto('http://127.0.0.1:47110/pilot',{waitUntil:'networkidle',timeout:30000}).catch(()=>{})
    await page.waitForTimeout(1200); await shot(page,'05-pilot-locked-mobile390.png',true)
    results.surfaces.push(await dump(page,'pilot-47110-mobile390-locked'))
    await ctx.close()
  }
  // ---- MC 47110 desktop locked, all routes ----
  const mcRoutes=[['dashboard','/'],['ide','/ide'],['agents','/agents'],['tasks','/tasks'],['threads','/threads'],['calendar','/calendar'],['coding','/coding'],['memories','/memories'],['evidence','/evidence'],['skills','/skills'],['lattice','/lattice'],['forge','/forge'],['observability','/observability'],['settings','/settings']]
  {
    const ctx = await browser.newContext({viewport:{width:1280,height:900}})
    const page = await ctx.newPage(); await wire(page,'mc-47110-desktop-locked')
    for(const [name,route] of mcRoutes){
      await page.goto('http://127.0.0.1:47110/mission-control'+route,{waitUntil:'domcontentloaded',timeout:30000}).catch(e=>results.badResponses['mc-47110-desktop-locked'].push('goto '+route+' '+e.message.slice(0,120)))
      await page.waitForTimeout(1800)
      await shot(page,`mc47110-locked-${name}-desktop.png`)
      results.surfaces.push(await dump(page,`mc-47110-locked-${name}`))
    }
    results.surfaces.push({label:'mc-focus-seq-dashboard', focusSeq: await (async()=>{ await page.goto('http://127.0.0.1:47110/mission-control/',{waitUntil:'domcontentloaded'}); await page.waitForTimeout(1500); return tabWalk(page,8)})()})
    // unlock MC via Settings (memory only)
    if(hasToken){
      await page.goto('http://127.0.0.1:47110/mission-control/settings',{waitUntil:'domcontentloaded'}); await page.waitForTimeout(1500)
      await page.fill('#mc-owner-token', token).catch(e=>results.badResponses['mc-47110-desktop-locked'].push('fill settings:'+e.message.slice(0,120)))
      await page.waitForTimeout(300)
      await shot(page,'mc47110-settings-token-masked.png')
      // click Save (submit) — verifies token, sets in-memory state only
      await page.locator('button[type="submit"]').first().click().catch(()=>{})
      await page.waitForTimeout(3500)
      await shot(page,'mc47110-settings-after-save.png')
      results.surfaces.push(await dump(page,'mc-47110-settings-after-token-save'))
      for(const [name,route] of [['dashboard','/'],['agents','/agents'],['tasks','/tasks'],['ide','/ide'],['lattice','/lattice'],['forge','/forge'],['memories','/memories'],['evidence','/evidence'],['skills','/skills']]){
        await page.goto('http://127.0.0.1:47110/mission-control'+route,{waitUntil:'domcontentloaded',timeout:30000}).catch(()=>{})
        await page.waitForTimeout(2200)
        await shot(page,`mc47110-unlocked-${name}-desktop.png`)
        results.surfaces.push(await dump(page,`mc-47110-unlocked-${name}`))
      }
    }
    await ctx.close()
  }
  // ---- MC 47110 mobile locked dashboard + nav open ----
  {
    const ctx = await browser.newContext({viewport:{width:390,height:844}, isMobile:true, hasTouch:true})
    const page = await ctx.newPage(); await wire(page,'mc-47110-mobile390-locked')
    await page.goto('http://127.0.0.1:47110/mission-control/',{waitUntil:'domcontentloaded',timeout:30000}).catch(()=>{})
    await page.waitForTimeout(2000); await shot(page,'mc47110-locked-dashboard-mobile390.png')
    results.surfaces.push(await dump(page,'mc-47110-mobile390-dashboard'))
    await page.locator('button[aria-label="Open navigation"]').first().click().catch(()=>{})
    await page.waitForTimeout(800); await shot(page,'mc47110-mobile390-nav-open.png')
    results.surfaces.push(await dump(page,'mc-47110-mobile390-nav-open'))
    await ctx.close()
  }
  // ---- MC 8300 (e2e fixture) ----
  {
    const ctx = await browser.newContext({viewport:{width:1280,height:900}})
    const page = await ctx.newPage(); await wire(page,'mc-8300-desktop')
    await page.goto('http://127.0.0.1:8300/',{waitUntil:'domcontentloaded',timeout:30000}).catch(e=>results.badResponses['mc-8300-desktop'].push('goto:'+e.message.slice(0,150)))
    await page.waitForTimeout(2500); await shot(page,'mc8300-dashboard-desktop.png')
    results.surfaces.push(await dump(page,'mc-8300-dashboard'))
    await page.waitForTimeout(4000); await shot(page,'mc8300-dashboard-after6s.png')
    results.surfaces.push(await dump(page,'mc-8300-dashboard-after6s'))
    for(const [name,route] of [['agents','/agents'],['settings','/settings'],['ide','/ide']]){
      await page.goto('http://127.0.0.1:8300/mission-control'+route,{waitUntil:'domcontentloaded',timeout:30000}).catch(()=>{})
      await page.waitForTimeout(1800); await shot(page,`mc8300-${name}-desktop.png`)
      results.surfaces.push(await dump(page,`mc-8300-${name}`))
    }
    // does 8300 serve /pilot ?
    const resp = await page.goto('http://127.0.0.1:8300/pilot',{waitUntil:'domcontentloaded',timeout:15000}).catch(e=>null)
    results.surfaces.push({label:'mc8300-pilot-probe', status: resp?resp.status():null, url: page.url()})
    await ctx.close()
  }
  {
    const ctx = await browser.newContext({viewport:{width:390,height:844}, isMobile:true, hasTouch:true})
    const page = await ctx.newPage(); await wire(page,'mc-8300-mobile390')
    await page.goto('http://127.0.0.1:8300/mission-control/',{waitUntil:'domcontentloaded',timeout:30000}).catch(()=>{})
    await page.waitForTimeout(2000); await shot(page,'mc8300-dashboard-mobile390.png')
    results.surfaces.push(await dump(page,'mc-8300-mobile390-dashboard'))
    await ctx.close()
  }
} finally {
  await browser.close().catch(()=>{})
}
fs.writeFileSync(path.join(OUT,'audit-raw.json'), JSON.stringify(results,null,2))
console.log('DONE surfaces='+results.surfaces.length+' hasToken='+hasToken)
for(const [k,v] of Object.entries(results.badResponses)) if(v.length) console.log('BAD '+k+' :: '+[...new Set(v)].slice(0,12).join(' | '))
for(const [k,v] of Object.entries(results.console)) if(v.length) console.log('CONSOLE '+k+' :: '+[...new Set(v)].slice(0,8).join(' | '))
