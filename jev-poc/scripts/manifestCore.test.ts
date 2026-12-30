import { mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { collectEntries, findAudioPaths, seqWidth } from './manifestCore';

const TMP = join(process.cwd(), '.tmp-manifest-test');

function writeAudio(batch: string, seq: number, width: number, text: string) {
  const dir = join(TMP, batch);
  mkdirSync(dir, { recursive: true });
  const base = `${String(seq).padStart(width, '0')}-${batch}`;
  writeFileSync(join(dir, `${base}.wav`), 'fake');
  writeFileSync(join(dir, `${base}.txt`), text);
  writeFileSync(join(dir, `${base}.lab`), 'pau 0 100\n');
}

function writeCsv(batch: string, body: string) {
  mkdirSync(join(TMP, batch), { recursive: true });
  writeFileSync(join(TMP, batch, 'questions.csv'), `seq,text,answer,alt_answers\n${body}`);
}

function writePartial(batch: string, seq: number, width: number, exts: string[]) {
  const dir = join(TMP, batch);
  mkdirSync(dir, { recursive: true });
  const base = `${String(seq).padStart(width, '0')}-${batch}`;
  for (const ext of exts) {
    writeFileSync(join(dir, `${base}${ext}`), ext === '.txt' ? 'text' : 'x');
  }
}

beforeEach(() => {
  rmSync(TMP, { recursive: true, force: true });
  mkdirSync(TMP, { recursive: true });
});

afterEach(() => {
  rmSync(TMP, { recursive: true, force: true });
});

describe('buildEntries', () => {
  it('3 点が揃った行は音声あり', () => {
    writeAudio('20260101', 0, 1, '問題文');
    writeCsv('20260101', '0,問題文,答え,\n');
    const entries = collectEntries(TMP);
    expect(entries).toHaveLength(1);
    expect(entries[0]!.hasAudio).toBe(true);
    expect(entries[0]!.wav).toContain('.wav');
  });

  it('どの桁にもファイルが無い行は音声なし', () => {
    writeCsv('csvonly', '0,音声なしの問題,答え,\n');
    const entries = collectEntries(TMP);
    expect(entries).toHaveLength(1);
    expect(entries[0]!.hasAudio).toBe(false);
    expect(entries[0]!.wav).toBeNull();
  });

  it('想定桁に一部だけある行はエラー（他桁に 3 点そろっていても）', () => {
    // 想定桁は max seq+1 = 1（seq=0 のみ）→ width 1
    writePartial('20260101', 0, 1, ['.wav', '.txt']); // 一部
    writeAudio('20260101', 0, 2, '問題文'); // 他桁に 3 点
    writeCsv('20260101', '0,問題文,答え,\n');
    expect(() => collectEntries(TMP)).toThrow(/揃っていません/);
  });

  it('想定桁が空で別の桁に 3 点そろっている行は音声あり', () => {
    // CSV に seq=10 を足すと width=2。seq=0 の実ファイルは 1 桁のまま
    writeAudio('20260101', 0, 1, '問題文A');
    writeCsv('20260101', '0,問題文A,答えA,\n10,音声なしB,答えB,\n');
    const entries = collectEntries(TMP);
    expect(entries).toHaveLength(2);
    expect(entries[0]!.hasAudio).toBe(true);
    expect(entries[1]!.hasAudio).toBe(false);
  });

  it('.txt と CSV の text が違う行はエラー', () => {
    writeAudio('20260101', 0, 1, 'TXTの文');
    writeCsv('20260101', '0,CSVの文,答え,\n');
    expect(() => collectEntries(TMP)).toThrow(/一致しません/);
  });

  it('複数のバッチフォルダがまとめて読まれ、フォルダ名が batch になる', () => {
    writeCsv('b', '0,問題B,答えB,\n');
    writeCsv('a', '0,問題A,答えA,\n1,問題A1,答えA1,\n');
    const entries = collectEntries(TMP);
    expect(entries.map((e) => e.id)).toEqual(['a/0', 'a/1', 'b/0']);
    expect(entries.map((e) => e.batch)).toEqual(['a', 'a', 'b']);
  });

  it('音声パスはフォルダ名から組み立てられる', () => {
    writeAudio('20260821', 0, 1, '問題');
    writeCsv('20260821', '0,問題,答え,\n');
    expect(collectEntries(TMP)[0]!.wav).toBe('20260821/0-20260821.wav');
  });

  it('直下の questions.csv はエラー', () => {
    writeCsv('a', '0,問題,答え,\n');
    writeFileSync(join(TMP, 'questions.csv'), 'seq,text,answer,alt_answers\n');
    expect(() => collectEntries(TMP)).toThrow(/各バッチフォルダの questions.csv へ移してください/);
  });

  it('batch 列が残っている CSV はエラー', () => {
    mkdirSync(join(TMP, 'a'));
    writeFileSync(
      join(TMP, 'a', 'questions.csv'),
      'batch,seq,text,answer,alt_answers\na,0,問題,答え,\n',
    );
    expect(() => collectEntries(TMP)).toThrow(/batch 列を削除してください/);
  });

  it('questions.csv が無いフォルダと . で始まるフォルダは無視される', () => {
    mkdirSync(join(TMP, 'wip'));
    writeCsv('.hidden', '0,隠し,答え,\n');
    writeCsv('a', '0,問題,答え,\n');
    expect(collectEntries(TMP).map((e) => e.id)).toEqual(['a/0']);
  });

  it('どのフォルダにも CSV が無ければエラー', () => {
    mkdirSync(join(TMP, 'wip'));
    expect(() => collectEntries(TMP)).toThrow(/バッチフォルダがありません/);
  });

  it('2 階層目にだけ CSV があれば案内が出る', () => {
    mkdirSync(join(TMP, 'outer'));
    mkdirSync(join(TMP, 'outer', 'a'));
    writeFileSync(join(TMP, 'outer', 'a', 'questions.csv'), 'seq,text,answer,alt_answers\n');
    expect(() => collectEntries(TMP)).toThrow(/バッチフォルダを直接置いてください/);
  });

  it('0 バイトの CSV はエラー、ヘッダだけの CSV は他に問題があれば通る', () => {
    writeCsv('a', '0,問題,答え,\n');
    mkdirSync(join(TMP, 'b'));
    writeFileSync(join(TMP, 'b', 'questions.csv'), '');
    expect(() => collectEntries(TMP)).toThrow(/b\/questions.csv が空です/);
    writeCsv('b', '');
    expect(collectEntries(TMP).map((e) => e.id)).toEqual(['a/0']);
  });

  it('行のエラー文にフォルダ名つきの場所が付く', () => {
    writeCsv('a', '0,,答え,\n');
    expect(() => collectEntries(TMP)).toThrow(/a\/questions.csv 2 行目: text が空です/);
  });
});

describe('findAudioPaths / seqWidth', () => {
  it('seqWidth は出力数の桁', () => {
    expect(seqWidth(9)).toBe(1);
    expect(seqWidth(10)).toBe(2);
  });

  it('想定桁が空で一部だけの桁しか無ければ partial を返す', () => {
    writePartial('b', 0, 1, ['.wav']);
    const result = findAudioPaths(TMP, 'b', 0, 2);
    expect(Object.keys(result.found).length).toBe(1);
    expect(result.missing.length).toBeGreaterThan(0);
  });
});
