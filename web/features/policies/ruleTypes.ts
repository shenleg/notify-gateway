// 通知策略页面共用的数据形状与路由规则类型；表单草稿不作为请求数据。
export type Instance = { id: string; name: string; type: string; enabled: boolean; url?: string; settings?: { address?: string } };
export type Person = { id: string; name: string };
export type History = { trace_id: string; type: string; repository?: string; received_at: string };

export type RuleTemplate = {
  id: string; name: string; event_type?: string; target_field?: string; channel_type?: string;
  source_type?: string; rule_example?: { conditions: unknown };
};

export type Target = { kind: 'fixed_person'; person_id: string }
  | { kind: 'group_chat'; alias: string }
  | { kind: 'dynamic_person'; field: string; include_actor?: boolean };
export type Route = {
  id: string; name?: string; enabled: boolean; source_id: string; event_type: string;
  conditions: unknown; channel_ids: string[]; template_id: string; stop: boolean; targets?: Target[];
};
export type Draft = Omit<Route, 'conditions'> & { key: number; conditions: string };
export type SimulationDraft = { rules: Route[] };
// 粘贴的 JSON 由服务端校验；前端只区分两种输入方式。
export type SimulationEvent = { event: unknown; trace_id?: never } | { trace_id: string; event?: never };
export type SimulationInput = SimulationDraft & SimulationEvent;
export type RuleMatchResult = {
  rule_id: string; status: 'matched' | 'stopped' | 'filtered' | 'unmatched' | 'closed'; reason: string;
};
export type Plan = {
  reason: string; results: RuleMatchResult[];
  tasks: { rule_id: string; channel_id: string; address: string; target_kind?: string; target_id?: string; message: string; subject: string | null }[];
};
