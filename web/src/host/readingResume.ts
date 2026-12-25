/**
 * reading / readingEnded へ戻ったとき、投影が何をするか。
 *
 * 戻るのは、解除（release）、不正解からの継続、投影の再接続の 3 つ。
 * 不正解からの継続は、wrong の SE が終わり、司会者が「再開」を押してから動く。
 * 判断を 1 つの関数に切り出し、Vitest で確かめる。
 */
import type { Phase } from '../protocol';

export type ReadingReturn =
  /** 不正解の後、司会者の「再開」を待つ。音声も文字送りも止めたまま */
  | 'wait-resume'
  /** wrong の SE が鳴り終わるのを待つ。終われば再評価する */
  | 'wait-se'
  /** 全文を表示する（readingEnded に戻った） */
  | 'show-full'
  /** このページで一度も再生していない問題を、ジングル無しで先頭から再生する */
  | 'start-over'
  /** 止めた位置から続きを再生する */
  | 'resume'
  | 'none';

export function decideReadingReturn(input: {
  phase: Phase;
  paused: boolean;
  /** サーバの awaiting_resume。不正解で継続した後、司会者の「再開」を待っている */
  awaitingResume: boolean;
  /** judged(correct=false) を受け、SE がまだ鳴っている */
  waitingForSe: boolean;
  /** このページで、この問題の再生を一度でも始めたか */
  playedOnThisPage: boolean;
  /** 早押しで止めた状態（表示文字数を固定している）か */
  frozen: boolean;
  /** 全文を表示済みか */
  fullyShown: boolean;
}): ReadingReturn {
  if (input.paused) return 'none';

  if (input.phase === 'readingEnded') {
    // 読み切り済みなので音声は再生しない（終端に達した media 要素は先頭から
    // 再生されてしまう）。問題文だけを全文にする。SE を待つ必要も無い
    return input.fullyShown ? 'none' : 'show-full';
  }

  if (input.phase !== 'reading') return 'none';

  // 不正解の後は、司会者の「再開」まで動かさない。投影を再読み込みした場合も、
  // サーバが待ち状態を持っているので、先頭から再生し始めない
  if (input.awaitingResume) return 'wait-resume';

  // 再開が SE の終わる前に押された場合は、SE が鳴り終わってから問題音声を再開する
  // （出題時に set の後で読み上げを始めるのと同じ）。judged を伴わずに戻った場合
  // （解除、取りこぼし）は待たない
  if (input.waitingForSe) return 'wait-se';

  // buzzed の間に投影を読み込むと、最初の room_state の freeze() の時点では
  // 問題が未読み込みで、停止位置も、再生の記録も無い
  if (!input.playedOnThisPage) return 'start-over';

  return input.frozen ? 'resume' : 'none';
}
