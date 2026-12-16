// 通知策略页面共用的数据形状与路由规则类型；表单草稿不作为请求数据。
export type Instance = { id: string; name: string; type: string; enabled: boolean; url?: string };
export type PushRule = { template_id?: string; enabled: boolean; source_id: string; repository: string; branch: string; channel_id: string };
export type Person = { id: string; name: string };
export type History = { trace_id: string; type: string; repository?: string; received_at: string };

export type RuleTemplate = { id: string; name: string; event_type?: string; target_field?: string; channel_type?: string };

export type Target = { kind: 'fixed_person'; person_id: string }
  | { kind: 'group_chat'; alias: string }
  | { kind: 'dynamic_person'; field: string; include_actor?: boolean };
export type Route = {
  id: string; enabled: boolean; source_id: string; event_type: string;
  conditions: unknown; channel_ids: string[]; template_id: string; stop: boolean; targets?: Target[];
};
export type Draft = Omit<Route, 'conditions'> & { key: number; conditions: string };
export type SimulationDraft = { rules: Route[]; push_rule: PushRule };
// 粘贴的 JSON 由服务端校验；前端只区分两种输入方式。
export type SimulationEvent = { event: unknown; trace_id?: never } | { trace_id: string; event?: never };
export type SimulationInput = SimulationDraft & SimulationEvent;
export type Plan = {
  reason: string; results: { rule_id: string; reason: string }[];
  tasks: { rule_id: string; channel_id: string; address: string; target_kind?: string; target_id?: string; message: string; subject: string | null }[];
};
