import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Phase, RoomStateMessage } from '../protocol';
import { ControllerView } from './ControllerView';

afterEach(cleanup);

function make(phase: Phase, extra: Partial<RoomStateMessage> = {}): RoomStateMessage {
  return {
    type: 'room_state',
    round_id: 3,
    phase,
    players: [
      { id: 'p_1', name: '太郎', connected: true, locked_out: false, is_ai: false },
      { id: 'p_2', name: '次郎', connected: false, locked_out: true, is_ai: false },
    ],
    buzzed: null,
    question: {
      id: 'q1', text: '日本で一番高い山は？', audio_url: null, lab_url: null,
      char_interval_ms: 100, answers: ['富士山', 'ふじさん'],
    },
    judgement: null,
    ai_answer: null,
    remaining_questions: 4,
    total_questions: 10,
    ...extra,
  };
}

const noop = () => {};
function view(state: RoomStateMessage | null, handlers: Partial<Record<string, () => void>> = {}) {
  return render(
    <ControllerView state={state} connected onStart={handlers.start ?? noop} onTimeUp={handlers.timeUp ?? noop}
      onJudge={(correct) => (correct ? handlers.right : handlers.wrong)?.()} onRelease={handlers.release ?? noop}
      onContinue={handlers.continue ?? noop}
      onNext={handlers.next ?? noop} onResume={handlers.resume ?? noop} />,
  );
}
const buttons = () => screen.queryAllByRole('button').map((b) => b.textContent);

describe('ControllerView のボタン', () => {
  it('idle は出題する。一周済みなら注記を添える', () => {
    view(make('idle', { question: null }));
    expect(buttons()).toEqual(['出題する']);
    cleanup();
    view(make('idle', { question: null, remaining_questions: 0 }));
    expect(screen.getByText(/一周しました/)).toBeTruthy();
  });

  it('reading はボタンなし', () => {
    view(make('reading'));
    expect(buttons()).toEqual([]);
  });

  it('readingEnded はタイムアップ', () => {
    view(make('readingEnded'));
    expect(buttons()).toEqual(['タイムアップ']);
  });

  it('不正解の後（再開待ち）は再開を出す。押すまで他のボタンは出さない', () => {
    const resume = vi.fn();
    view(make('reading', { awaiting_resume: true }), { continue: resume });
    expect(buttons()).toEqual(['再開']);
    expect(screen.getByText(/再開を待っています/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '再開' }));
    expect(resume).toHaveBeenCalledTimes(1);
  });

  it('読み切り後の再開待ちは、再開とタイムアップを出す', () => {
    view(make('readingEnded', { awaiting_resume: true }));
    expect(buttons()).toEqual(['再開', 'タイムアップ']);
  });

  it('再開した後（awaiting_resume が false）は再開を出さない', () => {
    view(make('reading', { awaiting_resume: false }));
    expect(buttons()).toEqual([]);
  });

  it('buzzed は 正解 / 不正解（続ける） / 解除して続ける', () => {
    const right = vi.fn(), wrong = vi.fn(), release = vi.fn();
    view(make('buzzed', { buzzed: { player_id: 'p_1', name: '太郎' } }), { right, wrong, release });
    expect(buttons()).toEqual(['正解', '不正解（続ける）', '解除して続ける']);
    fireEvent.click(screen.getByRole('button', { name: '正解' }));
    fireEvent.click(screen.getByText('不正解（続ける）'));
    fireEvent.click(screen.getByText('解除して続ける'));
    expect([right, wrong, release].map((f) => f.mock.calls.length)).toEqual([1, 1, 1]);
  });

  it.each(['timeUp', 'result'] as const)('%s は次の問題へ', (phase) => {
    view(make(phase));
    expect(buttons()).toEqual(['次の問題へ']);
  });

  it('paused 中は再開するだけ', () => {
    const resume = vi.fn();
    view(make('buzzed', { paused: true }), { resume });
    expect(buttons()).toEqual(['再開する']);
    fireEvent.click(screen.getByText('再開する'));
    expect(resume).toHaveBeenCalled();
  });
});

describe('ControllerView の表示', () => {
  it('出題した時点から全文と正解（別解を含む）を出す', () => {
    view(make('reading'));
    expect(screen.getByText('日本で一番高い山は？')).toBeTruthy();
    expect(screen.getByText('富士山')).toBeTruthy();
    expect(screen.getByText(/ふじさん/)).toBeTruthy();
  });

  it('回答権・AI の回答・お手つき・切断・残り数を出す', () => {
    view(make('buzzed', {
      buzzed: { player_id: 'p_1', name: '太郎' },
      ai_answer: {
        answer: '富士山', reason: '2/2', read_text: '',
        models: [{ label: 'Claude', answer: '富士山', elapsed_ms: 1 }],
      },
    }));
    expect(screen.getByText('太郎', { selector: 'strong' })).toBeTruthy();
    expect(screen.getByText(/Claude:/)).toBeTruthy();
    expect(screen.getByText(/お手つき/)).toBeTruthy();
    expect(screen.getByText(/切断/)).toBeTruthy();
    expect(screen.getByText(/残り 4 \/ 10/)).toBeTruthy();
  });
});
