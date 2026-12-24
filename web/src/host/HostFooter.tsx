/**
 * 投影のフッター。props だけで表示が決まるので Vitest で確かめられる。
 *
 * スマホ操作が ON の間は、進行ボタン（Controls）と「復元した大会を再開する」を
 * 出さず、状態表示に置き換える。スマホと投影の二重操作や、チェックの有る流れと
 * 無い流れが混ざるのを避けるため。
 */
import type { Phase } from '../protocol';
import { Controls } from './Controls';

type Props = {
  phase: Phase;
  paused: boolean;
  connected: boolean;
  controllerEnabled: boolean;
  /** スマホ操作が ON で、まだ投影が操作されていない（自動再生が拒否されうる） */
  needsAudioUnlock: boolean;
  /** 「AI回答を再実行」を出すか */
  showAiRetry: boolean;
  aiRetryDisabled: boolean;
  error: string | null;
  onUnlockAudio: () => void;
  onAiRetry: () => void;
  onResume: () => void;
  onStart: () => void;
  onTimeUp: () => void;
  onCheck: () => void;
  onJudge: (correct: boolean) => void;
  onRelease: () => void;
  onNext: () => void;
};

const PHASE_GUIDE: Record<Phase, string> = {
  idle: '出題待ち',
  reading: '読み上げ中',
  readingEnded: '読み切り（まだ押せます）',
  buzzed: '回答中',
  check: 'チェック中',
  timeUp: 'タイムアップ',
  result: '結果表示中',
};

export function HostFooter(props: Props) {
  const { phase, paused, connected, controllerEnabled } = props;

  return (
    <footer className="host-controls">
      {controllerEnabled ? (
        <div className="controller-status" role="status">
          <strong>スマホで操作中</strong>
          <span>{paused ? '復元後の再開待ち' : PHASE_GUIDE[phase]}</span>
        </div>
      ) : paused ? (
        <button className="control primary" disabled={!connected} onClick={props.onResume}>
          復元した大会を再開する
        </button>
      ) : (
        <Controls
          phase={phase}
          connected={connected}
          onStart={props.onStart}
          onTimeUp={props.onTimeUp}
          onCheck={props.onCheck}
          onJudge={props.onJudge}
          onRelease={props.onRelease}
          onNext={props.onNext}
        />
      )}
      {props.needsAudioUnlock && (
        <button className="control primary" onClick={props.onUnlockAudio}>
          クリックして音声を有効にする
        </button>
      )}
      {!paused && props.showAiRetry && (
        <button className="control" disabled={props.aiRetryDisabled} onClick={props.onAiRetry}>
          AI回答を再実行
        </button>
      )}
      {props.error !== null && <p className="host-error">{props.error}</p>}
    </footer>
  );
}
