import { describe, expect, it } from 'vitest';
import { decideReadingReturn } from './readingResume';

const base = {
  phase: 'reading' as const,
  paused: false,
  awaitingResume: false,
  waitingForSe: false,
  playedOnThisPage: true,
  frozen: true,
  fullyShown: false,
};

describe('decideReadingReturn', () => {
  it('不正解の後は、再開を押すまで待つ（SE が終わっていても）', () => {
    expect(decideReadingReturn({ ...base, awaitingResume: true })).toBe('wait-resume');
    expect(decideReadingReturn({ ...base, awaitingResume: true, waitingForSe: true })).toBe('wait-resume');
  });

  it('投影を読み込み直して待ち状態のままなら、先頭から再生し始めない', () => {
    expect(decideReadingReturn({ ...base, awaitingResume: true, playedOnThisPage: false, frozen: false }))
      .toBe('wait-resume');
  });

  it('再開が SE の終わる前に押されたら、SE が終わるまで待つ', () => {
    expect(decideReadingReturn({ ...base, awaitingResume: false, waitingForSe: true })).toBe('wait-se');
  });

  it('再開して SE も終わっていれば、続きから再開する', () => {
    expect(decideReadingReturn({ ...base, awaitingResume: false, waitingForSe: false })).toBe('resume');
  });

  it('readingEnded では、待っていても全文を表示する（読み上げは終わっている）', () => {
    expect(decideReadingReturn({ ...base, phase: 'readingEnded', awaitingResume: true })).toBe('show-full');
  });

  it('judged(correct=false) の後は SE が終わるまで待つ', () => {
    expect(decideReadingReturn({ ...base, waitingForSe: true })).toBe('wait-se');
  });

  it('SE が終われば続きから再開する', () => {
    expect(decideReadingReturn({ ...base, waitingForSe: false })).toBe('resume');
  });

  it('judged が無ければすぐ続きから再開する（解除・取りこぼし）', () => {
    expect(decideReadingReturn(base)).toBe('resume');
  });

  it('このページで一度も再生していなければ先頭から再生する（停止位置が無くても）', () => {
    expect(decideReadingReturn({ ...base, playedOnThisPage: false, frozen: false })).toBe('start-over');
  });

  it('先頭から再生する場合も、SE の間は待つ', () => {
    expect(decideReadingReturn({ ...base, playedOnThisPage: false, waitingForSe: true })).toBe('wait-se');
  });

  it('readingEnded に戻ったら全文を表示する。音声は再生しない', () => {
    expect(decideReadingReturn({ ...base, phase: 'readingEnded' })).toBe('show-full');
    expect(decideReadingReturn({ ...base, phase: 'readingEnded', playedOnThisPage: false })).toBe('show-full');
    expect(decideReadingReturn({ ...base, phase: 'readingEnded', waitingForSe: true })).toBe('show-full');
  });

  it('全文が表示済みなら何もしない', () => {
    expect(decideReadingReturn({ ...base, phase: 'readingEnded', fullyShown: true })).toBe('none');
  });

  it('再生中（停止していない）なら何もしない', () => {
    expect(decideReadingReturn({ ...base, frozen: false })).toBe('none');
  });

  it('paused や reading 以外では何もしない', () => {
    expect(decideReadingReturn({ ...base, paused: true })).toBe('none');
    expect(decideReadingReturn({ ...base, phase: 'buzzed' })).toBe('none');
  });
});
