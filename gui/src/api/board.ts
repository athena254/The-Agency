import {pilotRequest} from '../stores/auth'
import {workspaceRequest} from './conversation'

export interface Topic {
  id: string
  title: string
  thread_id: string
  work_id: string
  answer: number | null
  version: number
  saved: boolean
  reply_count: number
}
export interface Post {
  seq: number
  kind: string
  body: string
  actor_kind: string
  actor_id: string | null
  requested_role: string | null
  created_at: string
}
export interface Detail { topic: Topic; posts: Post[]; next_after: number | null }
export function boardRequest<T>(workspace: string | null, csrf: string | null, suffix:string, body?:unknown, signal?:AbortSignal) {
  const options={method:body?'POST':'GET', body,signal,csrf}
  return workspace
    ? workspaceRequest<T>('/api/workspaces/'+encodeURIComponent(workspace)+suffix,options)
    : pilotRequest<T>('/api/pilot'+suffix,options)
}
