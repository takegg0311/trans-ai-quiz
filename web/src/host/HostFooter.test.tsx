import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { HostFooter } from './HostFooter';

afterEach(cleanup);

const noop = () => {};
const base = {
  phase: 'idle' as const,
  paused: false,
  connected: true,
  controllerEnabled: false,
  needsAudioUnlock: false,
  showAiRetry: false,
  aiRetryDisabled: false,
  error: null,
  onUnlockAudio: noop, onAiRetry: noop, onResume: noop, onStart: noop, onTimeUp: noop,
  onCheck: noop, onJudge: noop, onRelease: noop, onNext: noop,
};
const names = () => screen.queryAllByRole('button').map((b) => b.textContent);

describe('HostFooter', () => {
  it('OFF では従来の Controls を出す', () => {
    render(<HostFooter {...base} />);
    expect(names()).toEqual(['出題する']);
    cleanup();
    render(<HostFooter {...base} phase="buzzed" />);
    expect(names()).toEqual(['チェック', '解除して続ける']);
  });

  it('OFF で paused なら再開ボタンを出す', () => {
    render(<HostFooter {...base} paused />);
    expect(names()).toEqual(['復元した大会を再開する']);
  });

  it.each(['idle', 'reading', 'readingEnded', 'buzzed', 'check', 'timeUp', 'result'] as const)(
    'ON の間（%s）は進行ボタンも状態表示も出さない', (phase) => {
      render(<HostFooter {...base} controllerEnabled phase={phase} />);
      expect(names()).toEqual([]);
      expect(screen.queryByRole('status')).toBeNull();
      expect(screen.queryByText(/スマホで操作中/)).toBeNull();
    },
  );

  it('ON で paused でも再開ボタンも状態表示も出さない', () => {
    render(<HostFooter {...base} controllerEnabled paused />);
    expect(names()).toEqual([]);
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('不正解の後の再開待ちは、OFF なら再開ボタンを出し、ON では出さない', () => {
    let continued = 0;
    render(<HostFooter {...base} phase="reading" awaitingResume onContinue={() => { continued += 1; }} />);
    expect(names()).toEqual(['再開']);
    screen.getByRole('button', { name: '再開' }).click();
    expect(continued).toBe(1);
    cleanup();
    render(<HostFooter {...base} phase="readingEnded" awaitingResume />);
    expect(names()).toEqual(['再開', 'タイムアップ']);
    cleanup();
    render(<HostFooter {...base} controllerEnabled phase="reading" awaitingResume />);
    expect(names()).toEqual([]);
  });

  it('音声を有効にするボタンは、必要なときだけ出す', () => {
    render(<HostFooter {...base} controllerEnabled needsAudioUnlock />);
    expect(names()).toEqual(['クリックして音声を有効にする']);
    cleanup();
    render(<HostFooter {...base} controllerEnabled />);
    expect(names()).toEqual([]);
  });

  it('AI 回答の再実行は ON でも残る', () => {
    render(<HostFooter {...base} controllerEnabled showAiRetry />);
    expect(names()).toEqual(['AI回答を再実行']);
  });
});
