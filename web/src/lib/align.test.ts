/**
 * 問題文と音声の同期（align.ts）のテスト。
 *
 * .lab は文字列で合成する。音素の中身は使われないので、発話区間ごとに 1 行（音素 a）とし、
 * その間を pau 行でつなぐ。
 */
import { describe, expect, it } from 'vitest';
import { buildAlignment, buildUniformAlignment, visibleLength } from './align';
import { parseLab } from './lab';

const HTK = 1e7;

/** 発話区間 [開始秒, 終了秒] の並びから .lab を作る。末尾には 0.5 秒の pau を足す */
function makeLab(segments: [number, number][]) {
  const u = (sec: number) => Math.round(sec * HTK);
  const lines: string[] = [];
  let cursor = 0;
  for (const [start, end] of segments) {
    if (start > cursor) lines.push(`${u(cursor)} ${u(start)} pau`);
    lines.push(`${u(start)} ${u(end)} a`);
    cursor = end;
  }
  lines.push(`${u(cursor)} ${u(cursor + 0.5)} pau`);
  return parseLab(lines.join('\n'));
}

function chunkTexts(text: string, alignment: ReturnType<typeof buildAlignment>) {
  const chars = [...text];
  return alignment.chunks.map((chunk) => chars.slice(chunk.charStart, chunk.charEnd).join(''));
}

/** チャンクの時刻・文字数と、パートの時刻（パート内部の文字数は比較しない） */
function shape(alignment: ReturnType<typeof buildAlignment>) {
  return alignment.chunks.map((chunk) => ({
    start: chunk.start,
    end: chunk.end,
    charStart: chunk.charStart,
    charEnd: chunk.charEnd,
    parts: chunk.parts.map((part) => ({ start: part.start, end: part.end })),
  }));
}

describe('回帰: 括弧・中黒・空白を含まない文', () => {
  // 期待値は改修前の align.ts で記録した固定値

  it('読点 2 つ・発話区間 3 つ（数が一致する）', () => {
    const text = '今日は晴れですが、明日は雨でしょう。さて何でしょう？';
    const alignment = buildAlignment(
      text,
      makeLab([
        [0.2, 1.5],
        [2.0, 3.5],
        [4.0, 5.5],
      ]),
    );
    expect(shape(alignment)).toEqual([
      { start: 0.2, end: 1.5, charStart: 0, charEnd: 9, parts: [{ start: 0.2, end: 1.5 }] },
      { start: 2, end: 3.5, charStart: 9, charEnd: 18, parts: [{ start: 2, end: 3.5 }] },
      { start: 4, end: 5.5, charStart: 18, charEnd: 26, parts: [{ start: 4, end: 5.5 }] },
    ]);
  });

  it('読点 1 つ・発話区間 4 つ（息継ぎで音声側が多い）', () => {
    const alignment = buildAlignment(
      '今日は晴れですが、明日は雨でしょう？',
      makeLab([
        [0.2, 1.0],
        [1.2, 2.0],
        [2.6, 3.4],
        [3.9, 4.8],
      ]),
    );
    expect(shape(alignment)).toEqual([
      {
        start: 0.2,
        end: 2,
        charStart: 0,
        charEnd: 9,
        parts: [
          { start: 0.2, end: 1 },
          { start: 1.2, end: 2 },
        ],
      },
      {
        start: 2.6,
        end: 4.8,
        charStart: 9,
        charEnd: 18,
        parts: [
          { start: 2.6, end: 3.4 },
          { start: 3.9, end: 4.8 },
        ],
      },
    ]);
  });

  it('読点 3 つ・発話区間 2 つ（文字側が多い）', () => {
    const alignment = buildAlignment(
      'A、B、C、Dです',
      makeLab([
        [0.2, 2.0],
        [2.6, 4.0],
      ]),
    );
    expect(shape(alignment)).toEqual([
      { start: 0.2, end: 2, charStart: 0, charEnd: 4, parts: [{ start: 0.2, end: 2 }] },
      { start: 2.6, end: 4, charStart: 4, charEnd: 9, parts: [{ start: 2.6, end: 4 }] },
    ]);
  });
});

const QUOTE_TEXT =
  '「英弘」「久化」「広至」「万和」「万保」といった候補の中から選ばれた、現在の元号は何でしょう？';
const QUOTE_SEGMENTS: [number, number][] = [
  [0.2, 0.69],
  [1.38, 1.89],
  [2.46, 3.05],
  [3.71, 4.24],
  [4.76, 5.3],
  [5.34, 7.14],
  [7.65, 9.34],
];

/** 全チャンクが重み 1 以上の文字を含む（文全体が読まない文字だけの場合を除く） */
function expectEveryChunkReadable(text: string, alignment: ReturnType<typeof buildAlignment>) {
  for (const chunk of chunkTexts(text, alignment)) {
    expect(chunk).toMatch(/[^「」『』（）()・、。，．？！?!\s]/);
  }
}

describe('括弧の連続（例の問題）', () => {
  const alignment = buildAlignment(QUOTE_TEXT, makeLab(QUOTE_SEGMENTS));

  it('括弧ごとのチャンクになり、発話区間と 1 対 1 に対応する', () => {
    expect(chunkTexts(QUOTE_TEXT, alignment)).toEqual([
      '「英弘」',
      '「久化」',
      '「広至」',
      '「万和」',
      '「万保」',
      'といった候補の中から選ばれた、',
      '現在の元号は何でしょう？',
    ]);
    expectEveryChunkReadable(QUOTE_TEXT, alignment);
  });

  it('括弧と句読点は読まず、隣の文字と同時に表示する', () => {
    // 開き括弧は直後の文字より先に出ない
    expect(visibleLength(alignment, 0.35)).toBe(0);
    expect(visibleLength(alignment, 0.6)).toBe(2);
    // 閉じ括弧は直前の文字と同時に出て、無音中はそのまま待つ
    expect(visibleLength(alignment, 0.69)).toBe(4);
    expect(visibleLength(alignment, 1.0)).toBe(4);
    // 読点の重み 0: 読み終えるまで出ない
    expect(visibleLength(alignment, 7.1)).toBe(33);
    expect(visibleLength(alignment, 7.4)).toBe(35);
    expect(visibleLength(alignment, 100)).toBe([...QUOTE_TEXT].length);
  });
});

describe('括弧で pau が入らないケース（弱い区切りの優先統合）', () => {
  const text = '長い前置きの文章ですね「短」、何？';

  it('文字側が多いとき、読点を越えて統合しない', () => {
    const alignment = buildAlignment(
      text,
      makeLab([
        [0.2, 2.0],
        [2.5, 2.9],
      ]),
    );
    expect(chunkTexts(text, alignment)).toEqual(['長い前置きの文章ですね「短」、', '何？']);
    expect(alignment.chunks.map((c) => [c.charStart, c.charEnd])).toEqual([
      [0, 15],
      [15, 17],
    ]);
  });

  it('音声側が多いとき、記号だけのチャンクを作らない', () => {
    const alignment = buildAlignment(
      text,
      makeLab([
        [0.2, 1.0],
        [1.05, 2.0],
        [2.5, 2.8],
        [3.3, 3.6],
      ]),
    );
    expect(chunkTexts(text, alignment)).toEqual(['長い前置きの文章ですね', '「短」、', '何？']);
    expect(alignment.chunks.map((c) => [c.charStart, c.charEnd])).toEqual([
      [0, 11],
      [11, 15],
      [15, 17],
    ]);
    expect(alignment.chunks[0]!.parts).toHaveLength(2);
    expectEveryChunkReadable(text, alignment);
  });
});

describe('入れ子の括弧', () => {
  it('開き括弧だけのチャンクは後ろへ寄せる', () => {
    const text = '作家が書いた「『魔女』の本」は何？';
    const alignment = buildAlignment(
      text,
      makeLab([
        [0.2, 1.4],
        [2.0, 2.8],
        [3.4, 4.0],
        [4.6, 5.4],
      ]),
    );
    expect(chunkTexts(text, alignment)).toEqual(['作家が書いた', '「『魔女』', 'の本」', 'は何？']);
    expect(alignment.chunks.map((c) => [c.charStart, c.charEnd])).toEqual([
      [0, 6],
      [6, 11],
      [11, 14],
      [14, 17],
    ]);
    expectEveryChunkReadable(text, alignment);
  });
});

describe('端のケース', () => {
  it.each(['？', '「」'])('全文が読まない文字だけ（%s）でも有限の整数を返す', (text) => {
    const alignment = buildAlignment(text, makeLab([[0.2, 1.0]]));
    expect(alignment.chunks).toHaveLength(1);
    expect(alignment.chunks[0]!.charStart).toBe(0);
    expect(alignment.chunks[0]!.charEnd).toBe(text.length);
    for (const time of [0, 0.2, 0.5, 0.9, 1.0, 5]) {
      const length = visibleLength(alignment, time);
      expect(Number.isInteger(length)).toBe(true);
    }
    expect(visibleLength(alignment, 5)).toBe(text.length);
  });

  it.each(['次の言葉は「', '」で始まる文は何？'])('記号だけのチャンクを作らない（%s）', (text) => {
    const alignment = buildAlignment(
      text,
      makeLab([
        [0.2, 1.0],
        [1.8, 2.6],
      ]),
    );
    expectEveryChunkReadable(text, alignment);
    expect(alignment.chunks.at(-1)!.charEnd).toBe([...text].length);
    expect(visibleLength(alignment, 10)).toBe([...text].length);
  });
});

describe('複数パートのチャンクの内部に読まない文字がある場合', () => {
  it('区間の境目の空白は前のパートの末尾へ寄る', () => {
    const text = 'あいう えおか？';
    const alignment = buildAlignment(
      text,
      makeLab([
        [0.2, 1.2],
        [1.4, 2.4],
      ]),
    );
    expect(alignment.chunks).toHaveLength(1);
    expect(alignment.chunks[0]!.parts.map((p) => [p.charStart, p.charEnd])).toEqual([
      [0, 4],
      [4, 8],
    ]);
    // 1 つ目のパートの終わりと、パート間の無音中は 4 文字（空白まで）
    expect(visibleLength(alignment, 1.2)).toBe(4);
    expect(visibleLength(alignment, 1.3)).toBe(4);
    expect(visibleLength(alignment, 10)).toBe(8);
  });
});

describe('音声なし問題', () => {
  it('括弧・句読点・空白を含んでも 1 文字ずつ等速に増える', () => {
    const text = '「あ」、い う。';
    const alignment = buildUniformAlignment(text, 100);
    const count = [...text].length;
    for (let i = 0; i < count; i += 1) {
      expect(visibleLength(alignment, (i + 0.5) * 0.1)).toBe(i);
    }
    expect(visibleLength(alignment, count * 0.1)).toBe(count);
  });
});
