// 管理当前事件源的历史数据、模拟请求和显式目标测试发送。
import { useEffect, useRef, useState } from 'react';
import { loadRuleHistory, sendRuleTest, simulateRules } from './ruleRequests';
import type { History, Plan, SimulationDraft, SimulationEvent, SimulationInput } from './ruleTypes';

/** 加载 sourceId 的最近历史事件；返回列表或读取错误，不阻塞规则编辑。 */
export function useRuleHistory(sourceId: string) {
  const [history, setHistory] = useState<History[]>();
  const [historyError, setHistoryError] = useState('');
  useEffect(() => {
    let active = true;
    loadRuleHistory(sourceId).then(items => { if (active) setHistory(items); })
      .catch(err => { if (active) setHistoryError((err as Error).message); });
    return () => { active = false; };
  }, [sourceId]);
  return { history, historyError };
}

/**
 * 用 readDraft 取得 sourceId 的规则草稿，按 revision 的对象身份判断预览是否仍有效。
 * 返回输入、预览与操作；模拟错误保留为页面反馈，测试失败交给测试视图处理。
 */
export function useRuleSimulation(sourceId: string, readDraft: () => SimulationDraft, revision: object) {
  const [sample, setSample] = useState('');
  const [eventText, setEventText] = useState('');
  const [taskIndex, setTaskIndex] = useState(0);
  const [preview, setPreview] = useState<{ input: SimulationInput; plan: Plan; revision: object }>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const generation = useRef(0);
  // 编辑后的旧结果不能用于测试发送。
  const current = preview && preview.revision === revision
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
        let event: { source_id?: string } | null;
        try { event = JSON.parse(eventText); }
        catch { throw new Error('事件 JSON 格式错误'); }
        if (event?.source_id !== sourceId) throw new Error('事件 JSON 的 source_id 必须与当前事件源一致');
        data = { event };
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
