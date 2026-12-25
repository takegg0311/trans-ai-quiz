import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { RoundCompleteDialog } from './RoundCompleteDialog';

afterEach(cleanup);
const base = { phase: 'idle', paused: false, remaining: 0, total: 3, roundId: 4, cloud: true,
  onRestart: () => {}, onReplace: () => {} };
const dialog = () => screen.queryByRole('dialog');

describe('一周完了モーダル', () => {
  it('出題待ちで残り0なら表示する', () => {
    render(<RoundCompleteDialog {...base} />);
    expect(dialog()).not.toBeNull();
  });
  it.each([
    ['残りがある', { remaining: 1 }],
    ['出題中', { phase: 'reading' }],
    ['結果表示中', { phase: 'result' }],
    ['総数が0', { total: 0 }],
    ['paused', { paused: true }],
  ])('%s ときは表示しない', (_name, props) => {
    render(<RoundCompleteDialog {...base} {...props} />);
    expect(dialog()).toBeNull();
  });
  it('suppressed の間は出さず、解除すれば閉じていなければ出る', () => {
    const { rerender } = render(<RoundCompleteDialog {...base} suppressed />);
    expect(dialog()).toBeNull();
    rerender(<RoundCompleteDialog {...base} />);
    expect(dialog()).not.toBeNull();
  });
  it('「同じ問題で二周目を始める」で onRestart を呼ぶ', () => {
    const onRestart = vi.fn();
    render(<RoundCompleteDialog {...base} onRestart={onRestart} />);
    fireEvent.click(screen.getByText('同じ問題で二周目を始める'));
    expect(onRestart).toHaveBeenCalledOnce();
  });
  it('クラウド版では差し替えを選べ、ローカル版では出ない', () => {
    const onReplace = vi.fn();
    const { rerender } = render(<RoundCompleteDialog {...base} onReplace={onReplace} />);
    fireEvent.click(screen.getByText('新しい問題データに差し替える'));
    expect(onReplace).toHaveBeenCalledOnce();
    rerender(<RoundCompleteDialog {...base} cloud={false} onReplace={onReplace} />);
    expect(screen.queryByText('新しい問題データに差し替える')).toBeNull();
  });
  it('閉じると同じ roundId では出し直さず、roundId が変われば再び出る', () => {
    const { rerender } = render(<RoundCompleteDialog {...base} />);
    fireEvent.click(screen.getByText('閉じる'));
    expect(dialog()).toBeNull();
    rerender(<RoundCompleteDialog {...base} />);
    expect(dialog()).toBeNull();
    rerender(<RoundCompleteDialog {...base} roundId={5} />);
    expect(dialog()).not.toBeNull();
  });
  it('スマホ操作が ON の間は二周目を始めるボタンを出さない（差し替えと閉じるは残す）', () => {
    render(<RoundCompleteDialog {...base} controllerEnabled />);
    const names = screen.getAllByRole('button').map((b) => b.textContent);
    expect(names).toEqual(['新しい問題データに差し替える', '閉じる']);
  });
  it('OFF では二周目を始めるボタンを出す', () => {
    render(<RoundCompleteDialog {...base} />);
    expect(screen.getByRole('button', { name: '同じ問題で二周目を始める' })).toBeTruthy();
  });
});
