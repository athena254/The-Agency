import {test,expect} from '@playwright/test'
import type {BrowserContext,BrowserContextOptions,Page} from '@playwright/test'
import {expectTokenAccepted,gotoMC} from './helpers.js'

const ADMIN={id:'e2e-admin',secret:'e2e-admin-secret'}
const VIEWER={id:'e2e-viewer',secret:'e2e-viewer-secret'}
const WORKSPACE_A='e2e-workspace-a'
const WORKSPACE_B='e2e-workspace-b'
const SNAPSHOT_KEY='board-flash-snapshots'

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
 * Record every DOM snapshot that contains the marker, attributed to the
 * workspace the shell selector shows at that moment. Snapshots accumulate in
 * sessionStorage across route changes and reloads, so a leak painted in a later
 * scope can never be forgotten by navigation.
 */
async function installFlashRecorder(context:BrowserContext,marker:string):Promise<void>{
  await context.addInitScript((marker:string)=>{
    const snapshotKey='board-flash-snapshots'
    const markerKey='board-private-marker'
    try{sessionStorage.setItem(markerKey,marker)}catch{/* ignored */}
    let state:{total:number,leaks:{workspace:string|null,text:string}[]}={total:0,leaks:[]}
    try{const saved=sessionStorage.getItem(snapshotKey);if(saved)state=JSON.parse(saved)}catch{/* start fresh */}
    const flush=()=>{try{sessionStorage.setItem(snapshotKey,JSON.stringify(state))}catch{/* storage can be unavailable */}}
    const record=()=>{
      state.total+=1
      const text=document.body?document.body.textContent??'':''
      let current=''
      try{current=sessionStorage.getItem(markerKey)??''}catch{/* ignored */}
      if(current&&text.includes(current)){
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
  },marker)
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

/**
 * The board keys a thread on its workspace resource ID (require_human_scope
 * re-checks that resource), so resolve the seeded pilot thread's resource row.
 */
async function threadResourceId(page:Page,threadId:string):Promise<string>{
  const response=await page.request.get(`/api/workspaces/${WORKSPACE_A}/resources`)
  expect(response.ok(),`resources: ${response.status()}`).toBeTruthy()
  const rows=((await response.json()) as {resources:{id:string,kind:string,payload?:{pilot_id?:string}}[]}).resources
  const row=rows.find(entry=>entry.kind==='thread'&&entry.payload?.pilot_id===threadId)
  expect(row,'the seeded thread must be a workspace resource').toBeTruthy()
  return row!.id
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
  Two signed-in contexts, one board topic, one workspace switch and one revoked
  deep link.

  The administrator opens a topic whose title and body carry a unique SECRET and
  replies to it. The viewer cannot read it, gets no action control at all (no
  work.submit grant means nothing renders, not even disabled), and the flash
  recorder proves the SECRET is never painted in the viewer context. Switching
  the administrator's shell to workspace B drops the topic without ever painting
  it under B, and after the viewer's session is revoked the deep link returns to
  the sign-in gate.
*/
test('two signed-in contexts: workspace switch, revoked deep link and no private-text flash',async({browser})=>{
  test.setTimeout(180_000)
  const secret=`BOARD-SECRET-${Date.now().toString(36)}-${Math.random().toString(36).slice(2,8)}`
  const options=contextOptions()
  const contextA=await browser.newContext(options)
  const contextB=await browser.newContext(options)
  try{
    await installFlashRecorder(contextA,secret)
    await installFlashRecorder(contextB,secret)
    const pageA=await contextA.newPage()
    const pageB=await contextB.newPage()

    // Two independent signed-in humans: an Administrator and a Viewer.
    await signInHuman(pageA,ADMIN)
    await expect(pageA.getByTestId('workspace-selector')).toHaveValue(WORKSPACE_A)
    await signInHuman(pageB,VIEWER)

    // A seeds a workspace thread (owner bearer), admits human work on it and
    // opens a topic carrying the SECRET in title and body; the topic id is
    // captured from the URL.
    const csrf=(await (await pageA.request.get('/api/session')).json()).csrf_token as string
    const seeded=await pageA.request.post('/api/e2e/seed-workspace-channel',{headers:{Authorization:'Bearer '+(process.env.AGENCY_OWNER_TOKEN??'e2e-owner-token'),'X-Prototype-CSRF':csrf},data:{}})
    expect(seeded.ok(),`seed-workspace-channel: ${seeded.status()}`).toBeTruthy()
    const threadId=await threadResourceId(pageA,((await seeded.json()) as {thread_id:string}).thread_id)
    const admitted=await pageA.request.post(`/api/workspaces/${WORKSPACE_A}/work`,{data:{request_id:`e2e-admit-${Date.now().toString(36)}`,message:'Board topic admission',thread_id:threadId}})
    expect(admitted.ok(),`work admission: ${admitted.status()} ${await admitted.text()}`).toBeTruthy()
    const workId=((await admitted.json()) as {work_id:string}).work_id
    await navigateViaSidebar(pageA,'Board',/\/board/)
    await pageA.getByRole('button',{name:'Ask question'}).click()
    await pageA.getByLabel('Private thread ID').fill(threadId)
    await pageA.getByLabel('Work ID',{exact:true}).fill(workId)
    await pageA.getByLabel('Question title').fill(`Private ${secret}`)
    await pageA.getByLabel('Question',{exact:true}).fill(`Body ${secret}`)
    await pageA.getByRole('button',{name:'Post question'}).click()
    await expect(pageA).toHaveURL(/topic=/)
    const topicId=new URL(pageA.url()).searchParams.get('topic')??''
    expect(topicId,'the topic id comes from the URL').not.toBe('')
    await expect(pageA.getByText(secret).first()).toBeVisible()
    // A reply makes the Accept control relevant on a visible topic.
    await pageA.getByLabel('Reply',{exact:true}).fill('A second voice')
    await pageA.getByRole('button',{name:'Reply',exact:true}).click()
    await expect(pageA.getByRole('button',{name:'Accept',exact:true})).toBeVisible()

    // The viewer has no work.submit grant: no action renders, not even a
    // disabled one, and A's topic is not in B's directory.
    await navigateViaSidebar(pageB,'Board',/\/board/)
    await expect(pageB.getByText('No matching discussions.')).toBeVisible()
    await expect(pageB.getByRole('button',{name:'Ask question'})).toHaveCount(0)

    // An unauthorized topic deep link stays unavailable and control-free.
    await openDeepLink(pageB,`/mission-control/board?topic=${encodeURIComponent(topicId)}`)
    await expect(pageB.getByRole('alert').filter({hasText:'Discussion unavailable'})).toBeVisible()
    await expect(pageB.getByRole('button',{name:'Ask question'})).toHaveCount(0)
    await expect(pageB.getByLabel('Reply')).toHaveCount(0)
    await expect(pageB.getByRole('button',{name:'Accept',exact:true})).toHaveCount(0)
    await expect(pageB.getByText(secret)).toHaveCount(0)

    // Switching the administrator's shell to workspace B drops the topic: it
    // leaves the DOM and is never painted under B's scope.
    await pageA.getByTestId('workspace-selector').selectOption(WORKSPACE_B)
    await expect(pageA.getByText(secret)).toHaveCount(0)
    await expect(pageA.getByRole('alert').filter({hasText:'Discussion unavailable'})).toBeVisible()

    // Revoked session: the same deep link returns to the sign-in gate.
    const signOut=await pageB.request.delete('/api/workspaces/session')
    expect(signOut.ok()).toBeTruthy()
    await gotoMC(pageB,`/board?topic=${encodeURIComponent(topicId)}`)
    await expect(pageB.getByText('Select a signed-in workspace or connect the owner pilot.')).toBeVisible()
    await expect(pageB.getByText(secret)).toHaveCount(0)
    await expect(pageB.getByLabel('Reply')).toHaveCount(0)

    const flashA=await readSnapshots(pageA)
    expect(flashA.total,'the recorder observed the administrator context').toBeGreaterThan(0)
    expect(flashA.leaks.some(leak=>leak.workspace===WORKSPACE_A),'sanity: the SECRET was recorded while workspace A was selected').toBe(true)
    expect(flashA.leaks.filter(leak=>leak.workspace===WORKSPACE_B),'workspace B never paints workspace A private text').toEqual([])
    const flashB=await readSnapshots(pageB)
    expect(flashB.total,'the recorder observed the viewer context').toBeGreaterThan(0)
    expect(flashB.leaks,'the viewer context never paints the SECRET').toEqual([])
  }finally{
    await contextA.close()
    await contextB.close()
  }
})
