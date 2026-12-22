import {test,expect} from '@playwright/test'
import type {BrowserContext,BrowserContextOptions,Page} from '@playwright/test'
import {expectTokenAccepted,gotoMC} from './helpers.js'

const ADMIN={id:'e2e-admin',secret:'e2e-admin-secret'}
const VIEWER={id:'e2e-viewer',secret:'e2e-viewer-secret'}
const WORKSPACE_A='e2e-workspace-a'
const WORKSPACE_B='e2e-workspace-b'
const SNAPSHOT_KEY='board-flash-snapshots'
const MARKER_KEY='board-private-marker'

test('owner asks, replies, accepts, saves and reopens from the keyboard',async({page})=>{
 await gotoMC(page,'/settings')
 await page.getByLabel('Owner pilot bearer token').fill(process.env.AGENCY_OWNER_TOKEN??'e2e-owner-token')
 await page.getByRole('button',{name:'Save',exact:true}).click()
 await expectTokenAccepted(page)
 const nav=page.getByRole('button',{name:'Open navigation'})
 if(await nav.isVisible()) await nav.click()
 await page.getByRole('link',{name:'Board',exact:true}).first().click()
 await page.getByLabel('Search discussions').fill('no-match-12345')
 await expect(page.getByText('No matching discussions.')).toBeVisible()
 await page.getByRole('button',{name:'Ask question'}).click()
 const token=process.env.AGENCY_OWNER_TOKEN??'e2e-owner-token'
 const headers={Authorization:'Bearer '+token,'X-Prototype-CSRF':(await (await page.request.get('/api/session')).json()).csrf_token}
 const agents=(await (await page.request.get('/api/pilot/observe/agents',{headers})).json()).agents
 const tid=Date.now().toString()
 const result=await page.request.post('/api/pilot/threads',{headers,data:{request_id:'board-'+tid,title:'Board '+tid,kind:'group',participant_agent_ids:agents.filter((a:{revoked:boolean})=>!a.revoked).slice(0,2).map((a:{id:string})=>a.id)}})
 expect(result.ok()).toBeTruthy()
 await page.getByLabel('Group thread ID').fill((await result.json()).thread.id)
 await page.getByLabel('Question title').fill('Why retry?')
 await page.getByLabel('Question',{exact:true}).fill('One retry')
 await page.getByRole('button',{name:'Post question'}).press('Enter')
 await page.getByLabel('Reply',{exact:true}).fill('Check the receipt')
 await page.getByRole('button',{name:'Reply',exact:true}).click()
 await page.getByRole('button',{name:'Accept',exact:true}).click()
 await page.getByRole('button',{name:'Save accepted answer'}).click()
 await expect(page.getByRole('button',{name:'Unsave'})).toBeVisible()
 await page.getByRole('button',{name:'Reopen'}).click()
 await expect(page.getByLabel('Reply',{exact:true})).toBeVisible()
 await page.getByRole('button',{name:'Back to discussions'}).click()
 await expect(page.getByLabel('Search discussions')).toHaveValue('no-match-12345')
})

interface FlashSnapshots{total:number,leaks:{workspace:string|null,text:string}[]}

/** This project's baseURL and device options, so both contexts behave like `page`. */
function contextOptions():BrowserContextOptions{
  const use=test.info().project.use
  return{
    baseURL:use.baseURL,
    viewport:use.viewport,
    userAgent:use.userAgent,
    deviceScaleFactor:use.deviceScaleFactor,
    isMobile:use.isMobile,
    hasTouch:use.hasTouch,
  }
}

/**
 * Record every DOM snapshot that contains the marker (read from sessionStorage
 * at snapshot time), attributed to the workspace the shell selector shows.
 * Snapshots accumulate in sessionStorage across route changes and reloads, so a
 * leak painted in a later scope can never be forgotten by navigation.
 */
async function installFlashRecorder(context:BrowserContext):Promise<void>{
  await context.addInitScript(()=>{
    const snapshotKey='board-flash-snapshots'
    const markerKey='board-private-marker'
    let state:{total:number,leaks:{workspace:string|null,text:string}[]}={total:0,leaks:[]}
    try{const saved=sessionStorage.getItem(snapshotKey);if(saved)state=JSON.parse(saved)}catch{/* start fresh */}
    const flush=()=>{try{sessionStorage.setItem(snapshotKey,JSON.stringify(state))}catch{/* storage can be unavailable */}}
    const record=()=>{
      state.total+=1
      const text=document.body?document.body.textContent??'':''
      let marker=''
      try{marker=sessionStorage.getItem(markerKey)??''}catch{/* ignored */}
      if(marker&&text.includes(marker)){
        const selector=document.querySelector('#workspace-selector') as HTMLSelectElement|null
        state.leaks.push({workspace:selector?selector.value:null,text:text.slice(0,400)})
        if(state.leaks.length>20)state.leaks.shift()
      }
      flush()
    }
    new MutationObserver(record).observe(document,{subtree:true,childList:true,characterData:true})
    // A workspace switch only changes a form value, so sample the next frame:
    // whatever is still on screen there is exactly what the browser would paint.
    document.addEventListener('change',event=>{
      const target=event.target as HTMLElement|null
      if(target&&target.id==='workspace-selector')requestAnimationFrame(record)
    },true)
  })
}

async function setMarker(page:Page,marker:string):Promise<void>{
  await page.evaluate(([key,value])=>{try{sessionStorage.setItem(key,value)}catch{/* ignored */}},[MARKER_KEY,marker])
}

async function readSnapshots(page:Page):Promise<FlashSnapshots>{
  const raw=await page.evaluate(key=>{try{return sessionStorage.getItem(key)}catch{return null}},SNAPSHOT_KEY)
  return raw?JSON.parse(raw) as FlashSnapshots:{total:0,leaks:[]}
}

async function signInHuman(page:Page,account:{id:string,secret:string}):Promise<void>{
  await gotoMC(page,'/settings')
  await page.getByLabel('Human ID').fill(account.id)
  await page.getByLabel('Secret',{exact:true}).fill(account.secret)
  await page.getByRole('button',{name:'Sign in to workspaces'}).click()
  await expect(page.getByText(`Signed in as ${account.id}`).first()).toBeVisible()
}

async function navigateViaSidebar(page:Page,name:string,url:RegExp):Promise<void>{
  const openNav=page.getByRole('button',{name:'Open navigation'})
  if(await openNav.isVisible()) await openNav.click()
  await page.getByRole('navigation',{name:'Primary'}).getByRole('link',{name,exact:true}).click()
  await expect(page).toHaveURL(url)
}

/**
 * Deep-link inside the running SPA. A full page load would drop the in-memory
 * human workspace selection, so the link is opened the way Back/Forward does.
 */
async function openDeepLink(page:Page,path:string):Promise<void>{
  await page.evaluate(path=>{
    window.history.pushState({},' ',path)
    window.dispatchEvent(new PopStateEvent('popstate'))
  },path)
}

/*
  Two signed-in contexts, one workspace switch and one revoked deep link.

  The flash recorder proves that private text shown under one workspace is
  never painted under another: the administrator's private resource is real
  private text, the viewer never receives it, and a switch to workspace B must
  leave no snapshot of it attributed to B. The board itself is asserted
  fail-closed for the viewer: without work.submit no action control renders,
  and a deep link after sign-out returns to the sign-in gate.
*/
test('two signed-in contexts: workspace switch, revoked deep link and no private-text flash',async({browser})=>{
  test.setTimeout(180_000)
  const options=contextOptions()
  const contextA=await browser.newContext(options)
  const contextB=await browser.newContext(options)
  try{
    await installFlashRecorder(contextA)
    await installFlashRecorder(contextB)
    const pageA=await contextA.newPage()
    const pageB=await contextB.newPage()

    // Two independent signed-in humans: an Administrator and a Viewer.
    await signInHuman(pageA,ADMIN)
    await expect(pageA.getByTestId('workspace-selector')).toHaveValue(WORKSPACE_A)
    await signInHuman(pageB,VIEWER)

    // The administrator's private resource is real private text: the viewer's
    // directory never lists it, and its server ID is the flash marker.
    const resourcesA=pageA.getByTestId('workspace-resources-table')
    await expect(resourcesA).toContainText('E2E seeded forge job')
    await resourcesA.getByRole('row').filter({hasText:'E2E seeded forge job'}).filter({hasText:'private'}).getByRole('button',{name:'Details'}).click()
    const detailA=pageA.getByTestId('workspace-resource-detail')
    await expect(detailA).toBeVisible()
    const privateId=(await detailA.textContent())?.match(/res_[A-Za-z0-9_-]+/)?.[0]??''
    expect(privateId,'the private resource ID is the flash marker').not.toBe('')
    await setMarker(pageA,privateId)
    await setMarker(pageB,privateId)
    await expect(pageB.getByText(privateId)).toHaveCount(0)

    // Switch the administrator's shell to workspace B: the private text leaves
    // the DOM and no snapshot under B's scope may ever have contained it.
    await pageA.getByTestId('workspace-selector').selectOption(WORKSPACE_B)
    await expect(resourcesA).toHaveCount(0)
    await expect(pageA.getByText('No resources are visible to this session in this workspace.')).toBeVisible()
    await expect(pageA.getByText(privateId)).toHaveCount(0)

    // The viewer has no work.submit grant: the board renders no action at all,
    // not a disabled one.
    await navigateViaSidebar(pageB,'Board',/\/board/)
    await expect(pageB.getByRole('button',{name:'Ask question'})).toHaveCount(0)

    // An unauthorized topic deep link stays unavailable and control-free.
    await openDeepLink(pageB,'/mission-control/board?topic=topic-not-yours-0001')
    await expect(pageB.getByRole('alert').filter({hasText:'Discussion unavailable'})).toBeVisible()
    await expect(pageB.getByRole('button',{name:'Ask question'})).toHaveCount(0)
    await expect(pageB.getByLabel('Reply')).toHaveCount(0)
    await expect(pageB.getByRole('button',{name:'Accept',exact:true})).toHaveCount(0)

    // Revoked session: the same deep link returns to the sign-in gate.
    const signOut=await pageB.request.delete('/api/workspaces/session')
    expect(signOut.ok()).toBeTruthy()
    await gotoMC(pageB,'/board?topic=topic-not-yours-0001')
    await expect(pageB.getByText('Select a signed-in workspace or connect the owner pilot.')).toBeVisible()
    await expect(pageB.getByRole('button',{name:'Ask question'})).toHaveCount(0)
    await expect(pageB.getByLabel('Reply')).toHaveCount(0)

    const flashA=await readSnapshots(pageA)
    expect(flashA.total,'the recorder observed the administrator context').toBeGreaterThan(0)
    expect(flashA.leaks.filter(leak=>leak.workspace===WORKSPACE_B),'workspace B never paints workspace A private text').toEqual([])
    const flashB=await readSnapshots(pageB)
    expect(flashB.total,'the recorder observed the viewer context').toBeGreaterThan(0)
    expect(flashB.leaks,'the viewer context never paints the private marker').toEqual([])
  }finally{
    await contextA.close()
    await contextB.close()
  }
})
