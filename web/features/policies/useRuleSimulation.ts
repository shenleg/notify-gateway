// 管理规则模拟请求、预览有效性和显式目标测试发送。
import { useRef, useState } from 'react';
import { sendRuleTest, simulateRules } from './ruleRequests';
import type { Plan, SimulationDraft, SimulationEvent, SimulationInput } from './ruleTypes';

type Revision = readonly [object, object];

/**
 * 用 readDraft 取得规则草稿，按 revision 的两个草稿对象判断预览是否仍有效。
 * 返回输入、预览与操作；模拟错误保留为页面反馈，测试失败交给测试视图处理。
 */
export function useRuleSimulation(readDraft: () => SimulationDraft, revision: Revision) {
  const [sample, setSample] = useState('');
  const [eventText, setEventText] = useState('');
  const [taskIndex, setTaskIndex] = useState(0);
  const [preview, setPreview] = useState<{ input: SimulationInput; plan: Plan; revision: Revision }>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const generation = useRef(0);
  // 编辑后的旧结果不能用于测试发送；比较草稿而不是每次渲染都会生成的元组。
  const current = preview && preview.revision[0] === revision[0] && preview.revision[1] === revision[1]
    ? { plan: preview.plan, sendTest: (target: string) => sendRuleTest(preview.input, taskIndex, target) }
    : undefined;

  function clear() {
    setPreview(undefined);
    setTaskIndex(0);
    setError('');
    generation.current++;
  }

  function changeSample(value: string) {
    setSample(value);
    clear();
  }

  function changeEventText(value: string) {
    setEventText(value);
    clear();
  }

  async function simulate() {
    clear();
    const requested = generation.current;
    setBusy(true);
    try {
      const draft = readDraft();
      let data: SimulationEvent;
      if (sample === 'paste') {
        try { data = { event: JSON.parse(eventText) }; }
        catch { throw new Error('事件 JSON 格式错误'); }
      } else { data = { trace_id: sample }; }
      const input = { ...draft, ...data };
      const plan = await simulateRules(input);
      if (requested === generation.current) setPreview({ input, plan, revision });
    } catch (err) { if (requested === generation.current) setError((err as Error).message); }
    finally { setBusy(false); }
  }

  return { sample, eventText, taskIndex, current, busy, error, changeSample, changeEventText,
    selectTask: setTaskIndex, simulate };
}
