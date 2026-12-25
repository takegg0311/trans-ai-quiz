import { useState } from 'react';

type Props = {
  phase: string;
  paused: boolean;
  remaining: number;
  total: number;
  roundId: number;
  cloud: boolean;
  /** 大会設定を開いている間は重ねて出さない（閉じた記憶は保つため、アンマウントはしない） */
  suppressed?: boolean;
  /** スマホ操作が ON の間は「二周目を始める」を出さない（投影からの進行操作に当たるため） */
  controllerEnabled?: boolean;
  onRestart: () => void;
  onReplace: () => void;
};

/**
 * 問題を一周使い切ったとき（出題待ちで残り0）に出題者へ知らせる。
 * 閉じた記憶は round_id 単位でメモリ上にだけ持つ。ラウンドが変わるまで出し直さない。
 */
export function RoundCompleteDialog({ phase, paused, remaining, total, roundId, cloud, suppressed = false, controllerEnabled = false, onRestart, onReplace }: Props) {
  const [dismissedRound, setDismissedRound] = useState<number | null>(null);
  // paused 中はサーバが resume 以外を 409 で拒否するため出さない（再開すれば出る）。
  const visible = !suppressed && phase === 'idle' && !paused && remaining === 0 && total > 0 && dismissedRound !== roundId;
  if (!visible) return null;
  return (
    <div className="cloud-overlay">
      <section role="dialog" aria-modal="true" aria-labelledby="round-complete-title" className="cloud-dialog">
        <h2 id="round-complete-title">問題を一周しました</h2>
        <p>{total}問すべて出題しました。続けるには次のいずれかを選んでください。</p>
        {!controllerEnabled && <button className="control primary" onClick={onRestart}>同じ問題で二周目を始める</button>}
        {controllerEnabled && <p>スマホ操作中です。二周目はスマホから出題してください。</p>}
        {cloud && <button className="control" onClick={onReplace}>新しい問題データに差し替える</button>}
        <button className="control" onClick={() => setDismissedRound(roundId)}>閉じる</button>
      </section>
    </div>
  );
}
