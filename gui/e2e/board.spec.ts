import {test,expect} from '@playwright/test'
import {gotoMC,expectTokenAccepted} from './helpers.js'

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
