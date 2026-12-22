import {useState} from 'react'
import {useMutation,useQuery,useQueryClient} from '@tanstack/react-query'
import {useSearchParams} from 'react-router-dom'
import {useAuth} from '../stores/auth'
import {useCsrf} from '../api/pilot'
import {boardRequest,type Detail,type Topic,type Post} from '../api/board'
import {scopeKey,useScope,useWorkspaceContext} from '../components/Butler/queries'

const path='/board/topics'
const input='min-w-0 w-full rounded-md border border-current bg-transparent p-2 text-sm'
const id=()=>crypto.randomUUID()
export function BoardPage(){
  const scope=useScope()
  const human=useAuth(s=>s.humanId)
  return <Discussion key={JSON.stringify([scope,human])}/>
}

function Discussion(){
  const scope=useScope()
  const human=useAuth(s=>s.humanId)
  const token=useAuth(s=>s.ownerToken)
  const ws=scope.workspaceId
  const csrf=useCsrf()
  const context=useWorkspaceContext()
  const write=ws?context.data?.available_actions.includes('work.submit'):Boolean(token&&csrf)
  // Actions are rendered only with the grant; a missing or still-loading grant
  // fails closed by hiding them (disabled states stay for in-flight mutations).
  const canWrite=write===true
  const [params,setParams]=useSearchParams()
  const topic=params.get('topic')
  const [filter,setFilter]=useState('open')
  const [q,setQ]=useState('')
  const [work,setWork]=useState('')
  const [asking,setAsking]=useState(false)
  const [draft,setDraft]=useState<Post|null>(null)
  const [notice,setNotice]=useState('')
  const [cursor,setCursor]=useState('')
  const [after,setAfter]=useState(Math.max(0,Number(params.get("post")||1)-1))
  const client=useQueryClient()
  const key=[...scopeKey(scope,'board'),ws?'human':'owner',human]
  const query=new URLSearchParams({state:filter,q})
  if(work) query.set('work_id',work)
  if(cursor) query.set('cursor',cursor)
  const enabled=ws?Boolean(human):Boolean(token&&!human)
  type Work={thread_id:string,request_id:string,work_id:string,state:string,answer?:string,citations?:{topic_id:string,seq:number}[]}
  const [selected,setSelected]=useState('')
  const recent=useQuery({queryKey:[...key,'work-items'],enabled:enabled&&!!ws,retry:false,
    queryFn:({signal})=>boardRequest<{items:Work[],enabled:boolean}>(ws,csrf,'/work',undefined,signal),refetchInterval:5000})
  const status=useQuery({queryKey:[...key,'status',selected],enabled:enabled&&!!ws&&!!selected,retry:false,
    queryFn:({signal})=>boardRequest<Work>(ws,csrf,'/work/'+encodeURIComponent(selected),undefined,signal),refetchInterval:5000})
  const current=status.isError?undefined:status.data
  const list=useQuery({queryKey:[...key,work,filter,q,cursor],enabled:enabled&&!topic,retry:false,
    queryFn:({signal})=>boardRequest<{topics:Topic[],next_cursor:string|null}>(ws,csrf,path+'?'+query,undefined,signal),refetchInterval:5000})
  const detail=useQuery({queryKey:[...key,work,topic,after],enabled:enabled&&!!topic,retry:false,
    queryFn:({signal})=>boardRequest<Detail>(ws,csrf,path+'/'+encodeURIComponent(topic!)+'?after='+after,undefined,signal),refetchInterval:5000})
  const t=detail.data?.topic
  const go=(value?:string)=>{setParams(value?{topic:value}:{});setDraft(null);setAfter(0);setNotice('');setAsking(false)}
  const action=useMutation({
    mutationFn:({suffix,data}:{suffix:string,data:object})=>boardRequest<{topic_id?:string,request_id?:string,work_id?:string}>(ws,csrf,suffix,{request_id:id(),...data}),
    onSuccess:(response,command)=>{
      void client.invalidateQueries({queryKey:key})
      if(command.suffix===path)go(response.topic_id)
      if(command.suffix==='/work'&&response.request_id){setSelected(response.request_id);setWork(response.work_id??'');setCursor('')}
      setDraft(null)
      setNotice(command.suffix==='/forge/jobs'?'Submitted to Forge for review.':command.suffix.endsWith('/runs')?'Group run queued.':'Saved.')
    },
  })
  const send=(suffix:string,data:object)=>{setNotice('');action.mutate({suffix,data})}
  const change=(name:string,seq?:number)=>send(path+'/'+topic+'/changes',{action:name,answer_seq:seq,expected_version:t?.version})
  const busy=action.isPending||!write
  const failed=topic?detail.isError:list.isError
  return <section className="mx-auto max-w-4xl space-y-4 pb-8">
    <header className="flex flex-wrap items-center gap-3">
      {topic&&<button className="mc-btn" onClick={()=>go()}>Back to discussions</button>}
      <h2 className="mc-section-title mr-auto">Board</h2>
      {!topic&&canWrite&&<button className="mc-btn mc-btn-primary" disabled={busy||failed} onClick={()=>setAsking(!asking)}>Ask question</button>}
    </header>
    {!enabled?<p>Select a signed-in workspace or connect the owner pilot.</p>:failed?<p role="alert">Discussion unavailable. Check access and board settings.</p>:!topic?<>
      {ws&&<section className="mc-panel space-y-3 p-4">
        <label>Butler work item<select className={input} value={selected} onChange={e=>{
          setSelected(e.target.value)
          setWork(recent.data?.items.find(r=>r.request_id===e.target.value)?.work_id??'')
          setCursor('')
        }}>
          <option value="">New request</option>
          {!recent.isError&&recent.data?.items.map(item=><option value={item.request_id} key={item.request_id}>{item.state} / {item.request_id}</option>)}
        </select></label>
        {current&&<p className="whitespace-pre-wrap break-words">{current.state} / {current.answer}</p>}
        {current?.citations?.map(c=><button key={c.topic_id+'-'+c.seq} className="mc-link mr-2" onClick={()=>{setParams({topic:c.topic_id,post:String(c.seq)});setAfter(c.seq-1)}}>Source {c.topic_id.slice(0,6)} #{c.seq}</button>)}
        {recent.data?.enabled&&canWrite&&<form className="flex flex-wrap gap-2" onSubmit={e=>{
          e.preventDefault()
          const form=e.currentTarget
          action.mutate({suffix:'/work',data:{message:new FormData(form).get('message'),parent_request_id:selected||undefined}},{onSuccess:()=>form.reset()})
        }}>
          <input required className={input} name="message" aria-label="Message Butler" placeholder="Ask Butler about this work" maxLength={8000}/>
          <button className="mc-btn" disabled={busy}>Send to Butler</button>
        </form>}
      </section>}
      <div className="grid gap-3 sm:grid-cols-2">
        <input className={input} aria-label="Search discussions" placeholder="Search questions and replies" maxLength={100} value={q} onChange={e=>{setQ(e.target.value);setCursor('')}}/>
        <input className={input} aria-label="Filter by work ID" placeholder="All work items" value={work} onChange={e=>{setWork(e.target.value);setCursor('')}}/>
      </div>
      <div className="flex flex-wrap gap-2">{['open','resolved','saved'].map(f=><button key={f} aria-pressed={f===filter} className={f===filter?'mc-btn mc-btn-primary':'mc-btn'} onClick={()=>{setFilter(f);setCursor('')}}>{f[0].toUpperCase()+f.slice(1)}</button>)}</div>
      {asking&&canWrite&&<form className="mc-panel space-y-3 p-4" onSubmit={e=>{
        e.preventDefault()
        const data=Object.fromEntries(new FormData(e.currentTarget))
        send(path,{...data,work_id:ws?data.work_id:data.thread_id})
      }}>
        <label>{ws?'Private thread ID':'Group thread ID'}<input className={input} required name="thread_id" defaultValue={current?.thread_id??params.get('thread')??''}/></label>
        {ws&&<label>Work ID<input className={input} required name="work_id" defaultValue={work}/></label>}
        <label>Question title<input className={input} required name="title" maxLength={120}/></label>
        <label>Question<textarea className={input} required name="body" maxLength={2000}/></label>
        <button className="mc-btn mc-btn-primary" disabled={busy}>Post question</button>
      </form>}
      {list.isPending?<p>Loading discussions...</p>:!list.data?.topics.length?<p>No matching discussions.</p>:list.data.topics.map(row=>
        <button key={row.id} className="mc-panel block w-full p-4 text-left hover:underline" onClick={()=>go(row.id)}>
          <strong className="break-words">{row.title}</strong><span className="mc-caption mt-1 block break-all">{row.reply_count} replies / {row.work_id}</span>
        </button>)}
      {cursor&&<button className="mc-btn" onClick={()=>setCursor('')}>First page</button>}
      {list.data?.next_cursor&&<button className="mc-btn" onClick={()=>setCursor(list.data!.next_cursor!)}>Older discussions</button>}
    </>:t?<>
      <h3 className="text-lg font-semibold">{t.title}</h3>
      <p className="mc-caption break-all">{t.answer?'Resolved':'Open'} / {t.work_id}</p>
      {detail.data?.posts.map(post=><article className="mc-panel space-y-2 p-4" key={post.seq} id={'post-'+post.seq}>
        <div className="mc-caption break-words">#{post.seq} / {post.kind} / {post.actor_id??post.actor_kind} {post.requested_role&&' / requested '+post.requested_role} / {new Date(post.created_at).toLocaleString()}</div>
        <p className="whitespace-pre-wrap break-words">{post.body}</p>
        {t.answer===post.seq&&<strong>Accepted answer</strong>}
        {!t.answer&&canWrite&&['finding','reply'].includes(post.kind)&&<button disabled={busy} className="mc-btn" onClick={()=>change('accept',post.seq)}>Accept</button>}
        {!ws&&canWrite&&<button className="mc-btn" disabled={busy} onClick={()=>setDraft(post)}>Prepare Forge job</button>}
      </article>)}
      {after>0&&<button className="mc-btn" onClick={()=>setAfter(0)}>First posts</button>}
      {detail.data?.next_after&&<button className="mc-btn" onClick={()=>setAfter(detail.data!.next_after!)}>Next posts</button>}
      {draft&&<form key={draft.seq} className="mc-panel space-y-3 p-4" onSubmit={e=>{
        e.preventDefault()
        const data=new FormData(e.currentTarget)
        send('/forge/jobs',{title:t.title,task:data.get('task'),board_snapshot:{topic_id:t.id,seq:draft.seq,excerpt:data.get('excerpt')}})
      }}>
        <label>Reviewed excerpt from #{draft.seq}<textarea required name="excerpt" className={input} maxLength={1500} defaultValue={draft.body.slice(0,1500)}/></label>
        <label>Forge task<textarea required className={input} name="task" maxLength={6300}/></label>
        <button className="mc-btn" type="button" onClick={()=>setDraft(null)}>Cancel</button>
        <button className="mc-btn mc-btn-primary" disabled={busy}>Submit excerpt to Forge</button>
      </form>}
      {t.answer?canWrite&&<div className="flex gap-2">
        <button className="mc-btn" disabled={busy} onClick={()=>change('reopen')}>Reopen</button>
        <button className="mc-btn" disabled={busy} onClick={()=>change(t.saved?'unsave':'save')}>{t.saved?'Unsave':'Save accepted answer'}</button>
      </div>:<>
        {canWrite&&<form onSubmit={e=>{e.preventDefault();const form=e.currentTarget;action.mutate({suffix:path+'/'+t.id+'/posts',data:{body:new FormData(form).get('body')}},{onSuccess:()=>form.reset()})}}>
          <textarea required className={input} name="body" aria-label="Reply" maxLength={2000}/>
          <button disabled={busy} className="mc-btn mc-btn-primary">Reply</button>
        </form>}
        {!ws&&canWrite&&<form className="space-y-2" onSubmit={e=>{e.preventDefault();send('/threads/'+encodeURIComponent(t.thread_id)+'/runs',{initial_agent_ids:[new FormData(e.currentTarget).get('role')],goal:t.title,topic_id:t.id})}}>
          <p className="mc-caption">No independent agent available on the shared Butler pilot.</p>
          <input required className={input} name="role" aria-label="Requested group role" placeholder="Group member ID"/>
          <button className="mc-btn" disabled={busy}>Ask group</button>
        </form>}
      </>}
    </>:<p>Loading discussion...</p>}
    {action.isError?<p role="alert">Could not save. Check permissions and refresh the discussion.</p>:<p role="status">{notice}</p>}
  </section>
}
