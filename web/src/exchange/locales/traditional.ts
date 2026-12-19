import { ConverterFactory, type ConverterFunction } from "opencc-js/core";
import characters from "opencc-js/dict/STCharacters";
import variants from "opencc-js/dict/TWVariants";

// Keep the mobile bundle small by using OpenCC's character and variant tables
// with exchange terminology instead of including its full general phrasebook.
const terms = [
  ["委托", "委託"], ["注册", "註冊"], ["复用", "重複使用"], ["周期", "週期"],
  ["周末", "週末"], ["分钟", "分鐘"], ["分布", "分佈"], ["布局", "版面"],
  ["回归", "迴歸"], ["杠杆", "槓桿"], ["账户", "帳戶"], ["登录", "登入"],
  ["退出登录", "登出"], ["邮箱", "電子郵件"], ["信息", "資訊"], ["网络", "網路"],
  ["刷新", "重新整理"], ["窗口", "視窗"], ["加载", "載入"], ["数据", "資料"],
  ["消息", "訊息"], ["选项", "選項"], ["期权", "選擇權"], ["实时", "即時"],
  ["导出", "匯出"], ["支持", "支援"], ["止盈", "停利"], ["止损", "停損"],
] as const;

let convert: ConverterFunction | undefined;
export function traditional(text: string) {
  convert ??= ConverterFactory([terms, characters], [variants]);
  return convert(text);
}
