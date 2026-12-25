/**
 * 司会者のスマホの表示。props だけで決まるので Vitest で確かめられる。
 *
 * 出題した時点から問題文の全文と正解を出す（司会者本人の端末で、投影には映らない）。
 * ボタンは phase ごとに 1〜3 個に絞る。
 */
import type { Phase, RoomStateMessage } from '../protocol';

export type ControllerActions = {
  onStart: () => void;
  onTimeUp: () => void;
  onJudge: (correct: boolean) => void;
  onRelease: () => void;
  /** 不正解の後の「再開」 */
  onContinue: () => void;
  onNext: () => void;
  onResume: () => void;
};

type Props = ControllerActions & {
  state: RoomStateMessage | null;
  connected: boolean;
};

const PHASE_LABEL: Record<Phase, string> = {
  idle: '出題待ち',
  reading: '読み上げ中（早押し受付中）',
  readingEnded: '読み切り（まだ押せます）',
  buzzed: '回答中',
  check: 'チェック中',
  timeUp: 'タイムアップ',
  result: '結果',
};

export function ControllerView({ state, connected, ...actions }: Props) {
  if (state === null) {
    return (
      <main className="controller">
        <p className="host-error">{connected ? '状態を受け取っています…' : 'サーバに接続しています…'}</p>
      </main>
    );
  }

  const answers = state.question?.answers ?? null;
  const buzzedPlayer = state.buzzed !== null ? state.players.find((p) => p.id === state.buzzed?.player_id) : undefined;

  return (
    <main className="controller">
      <header className="controller-head">
        <span className="controller-phase">
          {state.awaiting_resume === true ? '不正解（再開を待っています）' : PHASE_LABEL[state.phase]}
        </span>
        <span className="controller-remaining">
          残り {state.remaining_questions} / {state.total_questions}
        </span>
      </header>
      {!connected && <p className="host-error">再接続しています…</p>}

      {state.question !== null && (
        <section className="controller-question">
          <h2>問題</h2>
          <p>{state.question.text}</p>
          {answers !== null && (
            <>
              <h2>正解</h2>
              <p className="controller-answer">
                <strong>{answers[0]}</strong>
                {answers.length > 1 && <span>（別解: {answers.slice(1).join('、')}）</span>}
              </p>
            </>
          )}
        </section>
      )}

      {state.buzzed !== null && (
        <p className="controller-buzzed">
          回答権: <strong>{state.buzzed.name}</strong>
          {buzzedPlayer?.is_ai === true && '（AI）'}
        </p>
      )}

      {state.ai_answer !== null && <AiSummary answer={state.ai_answer} />}

      <section className="controller-players">
        <h2>参加者</h2>
        <ul>
          {state.players.map((player) => (
            <li key={player.id} className={player.id === state.buzzed?.player_id ? 'buzzed' : undefined}>
              {player.name}
              {player.is_ai && '（AI）'}
              {player.locked_out && ' ✕お手つき'}
              {!player.connected && ' （切断）'}
            </li>
          ))}
        </ul>
      </section>

      <div className="controller-buttons">
        <Buttons state={state} connected={connected} {...actions} />
      </div>
    </main>
  );
}

function AiSummary({ answer }: { answer: NonNullable<RoomStateMessage['ai_answer']> }) {
  return (
    <section className="controller-ai">
      <h2>AI の回答</h2>
      <p>
        {answer.answer === null ? '回答できませんでした' : <strong>{answer.answer}</strong>}
        {answer.reason !== '' && `（${answer.reason}）`}
      </p>
      <ul>
        {answer.models.map((model) => (
          <li key={model.label}>
            {model.label}:{' '}
            {model.pending === true
              ? '応答待ち…'
              : model.error != null && model.error !== ''
                ? model.error
                : model.answer}
          </li>
        ))}
      </ul>
      {answer.models.some((model) => model.continuation != null && model.continuation !== '') && (
        <details>
          <summary>予測した問題文</summary>
          {answer.models.map(
            (model) =>
              model.continuation != null &&
              model.continuation !== '' && (
                <p key={model.label}>
                  {model.label}: {model.continuation}
                </p>
              ),
          )}
        </details>
      )}
    </section>
  );
}

function Buttons({ state, connected, ...actions }: Props & ControllerActions) {
  const disabled = !connected;

  // 復元後は、サーバが resume 以外を拒否する
  if (state?.paused === true) {
    return (
      <button type="button" className="control primary" disabled={disabled} onClick={actions.onResume}>
        再開する
      </button>
    );
  }

  switch (state?.phase) {
    case 'idle':
      return (
        <>
          {state.remaining_questions === 0 && state.total_questions > 0 && (
            <p className="control-hint">一周しました（出題すると二周目に入ります）</p>
          )}
          <button type="button" className="control primary" disabled={disabled} onClick={actions.onStart}>
            出題する
          </button>
        </>
      );
    case 'readingEnded':
      return (
        <>
          {state.awaiting_resume === true && (
            <button type="button" className="control primary" disabled={disabled} onClick={actions.onContinue}>
              再開
            </button>
          )}
          <button type="button" className={state.awaiting_resume === true ? 'control' : 'control primary'}
            disabled={disabled} onClick={actions.onTimeUp}>
            タイムアップ
          </button>
        </>
      );
    case 'buzzed':
    case 'check':
      return (
        <>
          <button type="button" className="control correct" disabled={disabled} onClick={() => actions.onJudge(true)}>
            正解
          </button>
          <button type="button" className="control wrong" disabled={disabled} onClick={() => actions.onJudge(false)}>
            不正解（続ける）
          </button>
          {state.phase === 'buzzed' && (
            <button type="button" className="control" disabled={disabled} onClick={actions.onRelease}>
              解除して続ける
            </button>
          )}
        </>
      );
    case 'timeUp':
    case 'result':
      return (
        <button type="button" className="control primary" disabled={disabled} onClick={actions.onNext}>
          次の問題へ
        </button>
      );
    case 'reading':
      // 不正解の後は、司会者の「再開」まで読み上げも早押しも止まっている
      if (state.awaiting_resume === true) {
        return (
          <button type="button" className="control primary" disabled={disabled} onClick={actions.onContinue}>
            再開
          </button>
        );
      }
      return <p className="control-hint">読み上げ中…（早押しを待っています）</p>;
    default:
      // reading はボタンなし。読み上げが終わるか誰かが押すのを待つ
      return <p className="control-hint">読み上げ中…（早押しを待っています）</p>;
  }
}
