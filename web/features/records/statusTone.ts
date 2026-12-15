// 事件、投递与渠道探测共用视觉等级，不改变接口状态值。
import type { Tone } from '../../shared/ui/controls';

const tones: Record<string, Tone> = {
  matched: 'success', success: 'success', sending: 'info', pending: 'info',
  failed: 'danger', temporary: 'warning', permanent: 'danger', connection_error: 'danger', rejected: 'danger',
  recovery_hold: 'warning', paused: 'warning', unknown: 'warning', partial: 'warning',
  transport_acknowledged: 'info', channel_unavailable: 'warning', missing_mapping: 'warning',
};

/** 返回 status 的展示等级；未定义状态保持中性，原状态文字仍由调用方提供。 */
export function statusTone(status: string): Tone {
  return tones[status] ?? 'neutral';
}
