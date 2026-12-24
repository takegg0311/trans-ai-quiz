import { describe, expect, it } from 'vitest';
import { aiAnswerMode } from './aiAnswerMode';

describe('aiAnswerMode', () => {
  it('AI が押した buzzed では総合回答だけ（回答が来る前から枠を出す）', () => {
    expect(aiAnswerMode({ phase: 'buzzed', buzzedIsAi: true, hasAnswer: true })).toEqual({ show: true, full: false });
    expect(aiAnswerMode({ phase: 'buzzed', buzzedIsAi: true, hasAnswer: false })).toEqual({ show: true, full: false });
  });

  it.each(['result', 'timeUp', 'check'] as const)('%s では人間が回答権を持っていても全体を出す', (phase) => {
    expect(aiAnswerMode({ phase, buzzedIsAi: false, hasAnswer: true })).toEqual({ show: true, full: true });
  });

  it('AI が不正解で継続した後（reading、人間が押した buzzed）は出さない', () => {
    expect(aiAnswerMode({ phase: 'reading', buzzedIsAi: false, hasAnswer: true }).show).toBe(false);
    expect(aiAnswerMode({ phase: 'buzzed', buzzedIsAi: false, hasAnswer: true }).show).toBe(false);
  });

  it('正解を出す phase でも回答が無く AI も押していなければ出さない', () => {
    expect(aiAnswerMode({ phase: 'result', buzzedIsAi: false, hasAnswer: false }).show).toBe(false);
  });
});
