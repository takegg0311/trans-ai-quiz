/**
 * 投影のフッター。props だけで表示が決まるので Vitest で確かめられる。
 *
 * スマホ操作が ON の間は、進行ボタン（Controls）と「復元した大会を再開する」を
 * 出さない。スマホと投影の二重操作や、チェックの有る流れと無い流れが混ざるのを
 * 避けるため。状態表示は出さない（投影は参加者も見るので、画面を静かに保つ）。
 */
import type { Phase } from '../protocol';
import { Controls } from './Controls';

type Props = {
  phase: Phase;
  paused: boolean;
  connected: boolean;
  controllerEnabled: boolean;
  /** 不正解の後の再開待ち。スマホ操作を OFF に戻したときに、投影から再開できるようにする */
  awaitingResume?: boolean;
  onContinue?: () => void;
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

export function HostFooter(props: Props) {
  const { phase, paused, connected, controllerEnabled } = props;

  return (
    <footer className="host-controls">
      {controllerEnabled ? null : paused ? (
        <button className="control primary" disabled={!connected} onClick={props.onResume}>
          復元した大会を再開する
        </button>
      ) : (
        <Controls
          phase={phase}
          connected={connected}
          awaitingResume={props.awaitingResume}
          onContinue={props.onContinue}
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
