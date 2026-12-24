/**
 * 投影で AI の回答をどう出すか。
 *
 * AI の回答は 2 段で露出する（サーバの Room._ai_answer_view と対）:
 *   - AI が回答権を持つ buzzed の間は総合回答（answer）だけ
 *   - 各モデルの回答と予測した問題文を含む全体は、正解を出す phase で
 *
 * 継続できるので、全体を早く出すと AI が不正解のあと他の参加者の手がかりになる。
 * 総合回答だけか全体かは phase で決める。models が空かどうかでは決めない
 * （全モデルが応答待ちの場合と見分けられないため）。
 */
import type { Phase } from '../protocol';

/** 正解を出す phase。server/app/room.py の ANSWER_VISIBLE_PHASES と揃える */
const ANSWER_VISIBLE_PHASES: readonly Phase[] = ['check', 'timeUp', 'result'];

export type AiAnswerMode = {
  /** AI の回答枠を出すか */
  show: boolean;
  /** 各モデルの回答と予測した問題文まで出すか。false なら総合回答だけ */
  full: boolean;
};

export function aiAnswerMode(input: {
  phase: Phase;
  /** 回答権を持っているのが AI か */
  buzzedIsAi: boolean;
  /** room_state に ai_answer が載っているか */
  hasAnswer: boolean;
}): AiAnswerMode {
  const full = ANSWER_VISIBLE_PHASES.includes(input.phase);
  // AI が回答権を持っていれば、合議が固まる前から枠を出す（考え中）。
  // 正解を出す phase では、人間が回答権を持っていても、載っていれば出す
  const show = input.buzzedIsAi || (full && input.hasAnswer);
  return { show, full };
}
