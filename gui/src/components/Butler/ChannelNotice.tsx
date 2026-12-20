/* Honest channel availability for the Butler thread directory. */

import { AlertTriangle, ShieldCheck } from 'lucide-react'
import { channelLabel, type ChannelState, type ConversationThread } from '../../api/conversation'

function reasonText(reason: string | null | undefined): string {
  return reason ? reason.replaceAll('_', ' ') : 'no verified channel identity'
}

export function ChannelNotice({
  channels,
  reason,
  thread,
  compact = false,
}: {
  channels: ChannelState[]
  reason?: string | null
  thread?: ConversationThread | null
  compact?: boolean
}) {
  const unverified = channels.filter((channel) => !channel.available || !channel.verified)
  const threadChannel = thread?.source_channel
  const threadBinding = thread?.verified_binding
  if (!channels.length && !reason && !threadChannel) return null

  return (
    <div
      className="mc-notice mt-2 flex flex-col gap-1"
      data-testid="channel-notice"
      role="status"
      aria-label="Channel availability"
    >
      {channels.length ? (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <span className="mc-label">Channels</span>
          {channels.map((channel) =>
            channel.available && channel.verified ? (
              <span key={channel.channel} className="flex items-center gap-1 text-xs">
                <ShieldCheck size={13} aria-hidden="true" />
                {channelLabel(channel.channel)} · Verified · can read history and relay
              </span>
            ) : (
              <span key={channel.channel} className="flex items-center gap-1 text-xs">
                <AlertTriangle size={13} aria-hidden="true" />
                {channelLabel(channel.channel)} · Unverified: {channel.message ?? reasonText(channel.reason)} · no relay
              </span>
            ),
          )}
        </div>
      ) : null}
      {!channels.length && reason ? (
        <span className="flex items-center gap-1 text-xs">
          <AlertTriangle size={13} aria-hidden="true" />
          Channel directory unavailable: {reasonText(reason)}
        </span>
      ) : null}
      {threadChannel ? (
        <span className="mc-caption">
          Source: {channelLabel(threadChannel)} ·{' '}
          {threadBinding === 'verified'
            ? 'Verified binding · history and relay permitted'
            : 'Unverified binding · no history, no relay'}
        </span>
      ) : null}
      {!compact && unverified.length ? (
        <span className="mc-caption">
          Only server-authorized verified threads appear in All.
        </span>
      ) : null}
    </div>
  )
}
