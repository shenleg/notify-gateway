// 封装群聊通讯录的管理请求，沿用现有整表保存接口。
import { api } from '../../shared/api/api';

export type GroupChatEntry = { alias: string; group_id: string };
const path = 'admin/group-chats';

/** 返回已保存的群聊映射，读取失败时拒绝。 */
export function loadGroupChats() {
  return api<GroupChatEntry[]>(path);
}

/** 用 entries 按原顺序替换通讯录并返回保存结果，失败时拒绝。 */
export function saveGroupChats(entries: GroupChatEntry[]) {
  return api<GroupChatEntry[]>(path, 'PUT', entries);
}
