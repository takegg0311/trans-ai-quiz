/**
 * 音声の再生位置から「問題文を何文字目まで表示すべきか」を求める。
 *
 * 音素列（.lab）と日本語表記（.txt）は文字数が対応しない（例: 「日本」= n i cl p o N）。
 * ブラウザ内で形態素解析なしに厳密なアライメントは解けないため、次の方式を採る:
 *
 *   1. .lab の無音（pau）で音声を発話チャンクに分割する
 *   2. .txt を読点・句点（強い区切り）と括弧・中黒（弱い区切り）で同数のチャンクに分割し、順に対応付ける
 *   3. チャンク内部は、そのチャンクの時間幅に対する経過時間の比例配分で文字を送る
 *
 * pau は問題文の読点位置とよく一致するため、チャンク境界では表示が実際の読みに追従する。
 * VOICEPEAK は括弧の前後にも読点より長い無音を入れることがある。括弧を区切りに
 * 加えないと、その無音が「長い pau」として誤った位置の境界に選ばれ、表示が音声より
 * 大きく先行する。そこで、開き括弧の直前と、閉じ括弧・中黒の直後も弱い区切りとして扱う。
 *
 * 括弧・中黒・句読点・空白は読まないので、チャンク内部の文字送りでは重み 0 とし、
 * 開き括弧は直後の文字、それ以外は直前の文字と同時に表示する（AlignedPart.shownAt）。
 *
 * ただし pau は読点位置だけでなく文中の息継ぎにも現れるため、1. と 2. の個数は
 * しばしば一致しない。そのまま先頭から対応付けると読点でない pau が境界として
 * 採用され、表示が音声から大きくずれる。そこで数が合わない場合は、多い側を
 * 少ない側の個数へ統合してから対応付ける（mergeSegments / mergeTextChunks を参照）。
 * 文字側を統合するときは、弱い区切りを先に消し、強い区切りは最後まで残す。
 *
 * より高精度な方式（読み仮名を付与して音素列とアライメント）へ差し替えられるよう、
 * 同期ロジックはこのモジュールに閉じ込めてある。公開するのは Alignment を組み立てる
 * buildAlignment / buildUniformAlignment と、それを読む visibleLength / visibleText /
 * alignmentDuration だけで、この契約さえ保てば内部方式は入れ替えられる。
 *
 * buildUniformAlignment は音声を持たない問題のための合成である。音声の有無で
 * 表示ロジックを分けないよう、等速の Alignment を作って同じ経路に乗せる。
 */
import type { LabFile, SpeechSegment } from './lab';

/** 強い区切りの文字。VOICEPEAK の読み上げはこれらの位置で pau が入りやすい */
const CHUNK_DELIMITERS = /[、。，．？！?!]/;

/** 開き括弧。直前を弱い区切りとし、表示は直後の文字と同時にする */
const OPEN_BRACKETS = /[「『（(]/;

/** 閉じ括弧と中黒。直後を弱い区切りとする */
const WEAK_AFTER = /[」』）)・]/;

/** 読まない文字（括弧・中黒・句読点・空白）。文字送りの重みを 0 にする */
const SILENT_CHARS = /[「」『』（）()・、。，．？！?!\s]/;

function weightOf(char: string): number {
  return SILENT_CHARS.test(char) ? 0 : 1;
}

/**
 * チャンク内部の 1 発話区間。統合で 1 チャンクにまとめた pau 区切りの単位で、
 * この粒度で文字を配分すると、チャンク内に無音を含む場合でも表示が読みに追従する。
 */
type AlignedPart = {
  /** 開始時刻（秒） */
  start: number;
  /** 終了時刻（秒） */
  end: number;
  /** 問題文全体における、この区間開始時点の表示済み文字数 */
  charStart: number;
  /** 問題文全体における、この区間終了時点の表示済み文字数 */
  charEnd: number;
  /**
   * 重み付きの文字送りの表。読まない文字（重み 0）に発話時間を配分しないために持つ。
   * 重み付きの進み u（0〜重みの総和）のとき、この区間内で表示済みの文字数が shownAt[u]。
   * 無いときは、区間内の全文字を同じ重さで均等に送る（音声なし問題や退避経路）。
   */
  shownAt?: number[];
};

/** 対応付けられた 1 チャンク分の情報 */
type AlignedChunk = {
  /** このチャンクが始まる時刻（秒） */
  start: number;
  /** このチャンクが終わる時刻（秒） */
  end: number;
  /** 問題文全体における、このチャンク開始時点の表示済み文字数 */
  charStart: number;
  /** 問題文全体における、このチャンク終了時点の表示済み文字数 */
  charEnd: number;
  /**
   * チャンクを構成する発話区間。統合していない場合は 1 要素。
   * 区間の切れ目（無音）では文字を進めないため、複数要素になることがある。
   */
  parts: AlignedPart[];
};

export type Alignment = {
  /** 問題文全文 */
  text: string;
  chunks: AlignedChunk[];
};

/** 文字側のチャンク。strong は、このチャンクの直後の区切りが強い（読点・句点）かどうか */
type TextChunk = { text: string; strong: boolean };

function isSilentOnly(text: string): boolean {
  return [...text].every((char) => weightOf(char) === 0);
}

function isOpenBracketsOnly(text: string): boolean {
  return [...text].every((char) => OPEN_BRACKETS.test(char));
}

/**
 * 問題文を区切り文字で分割する。
 *
 * 強い区切り（読点・句点）と閉じ括弧・中黒は直前のチャンクへ含め（「〜ですが、」までで
 * 1 チャンクとしたいため）、開き括弧は直後のチャンクの先頭に置く。
 * 重み 0 の文字だけのチャンクは音声の区間に割り当てられないため、隣へ寄せる
 * （開き括弧だけなら後ろ、それ以外は前。寄せ先が無ければ反対側）。
 */
function splitTextIntoChunks(text: string): TextChunk[] {
  const chunks: TextChunk[] = [];
  let current = '';

  for (const char of text) {
    if (OPEN_BRACKETS.test(char) && current !== '') {
      chunks.push({ text: current, strong: false });
      current = '';
    }
    current += char;
    if (CHUNK_DELIMITERS.test(char)) {
      chunks.push({ text: current, strong: true });
      current = '';
    } else if (WEAK_AFTER.test(char)) {
      chunks.push({ text: current, strong: false });
      current = '';
    }
  }
  if (current !== '') chunks.push({ text: current, strong: true });

  // 寄せた結果、強い区切りを含むチャンクは強い区切りとして扱う
  while (chunks.length > 1) {
    const index = chunks.findIndex((chunk) => isSilentOnly(chunk.text));
    if (index < 0) break;

    const target = isOpenBracketsOnly(chunks[index]!.text)
      ? index + 1 < chunks.length
        ? index + 1
        : index - 1
      : index > 0
        ? index - 1
        : index + 1;
    const [first, second] = target < index ? [target, index] : [index, target];
    chunks.splice(first, 2, {
      text: chunks[first]!.text + chunks[second]!.text,
      strong: chunks[first]!.strong || chunks[second]!.strong,
    });
  }

  return chunks;
}

/**
 * 統合しても残したい境界を、区間の隙間（pau）が長い順に count 個選ぶ。
 *
 * 返すのは「その要素の直前で区切る」インデックスの集合。読点相当の pau は
 * 文中の息継ぎより有意に長い、という性質を利用している。長さが同じ隙間が
 * 並んだ場合は前方を優先し、結果が入力順で安定するようにしている。
 */
function pickBoundaries(segments: SpeechSegment[], count: number): Set<number> {
  const gaps = segments.slice(1).map((segment, index) => ({
    // segments[index + 1] の直前で区切る
    index: index + 1,
    length: segment.start - segments[index]!.end,
  }));

  gaps.sort((a, b) => b.length - a.length || a.index - b.index);

  return new Set(gaps.slice(0, count).map((gap) => gap.index));
}

/**
 * 発話区間を targetCount 個のグループへ統合する。
 *
 * 文中の息継ぎで生じた短い pau を境界から外し、読点相当の長い pau だけを
 * 残すことで、文字側のチャンクと 1 対 1 に対応させる。
 *
 * 統合しても元の区間は捨てず、グループ（= チャンク）を構成する区間の配列として返す。
 * 吸収した pau の位置で文字を止めるため、この情報を後段の配分で使う。
 */
function mergeSegments(segments: SpeechSegment[], targetCount: number): SpeechSegment[][] {
  if (segments.length <= targetCount) return segments.map((segment) => [segment]);

  const boundaries = pickBoundaries(segments, targetCount - 1);
  const merged: SpeechSegment[][] = [];
  let current: SpeechSegment[] = [segments[0]!];

  for (let i = 1; i < segments.length; i += 1) {
    const segment = segments[i]!;
    if (boundaries.has(i)) {
      merged.push(current);
      current = [segment];
    } else {
      // 境界にしない pau はチャンクの内部に残す（文字はそこで進めない）
      current.push(segment);
    }
  }
  merged.push(current);

  return merged;
}

/**
 * 文字チャンクを targetCount 個へ統合する。
 *
 * 音声側の区間のほうが少ない場合に使う。どの区切りが pau になっていないかは
 * 文字列からは判断できないが、括弧は読点より pau にならないことが多いため、
 * 弱い区切りを先に統合し、強い区切りは弱い区切りがなくなってから統合する。
 * 同じ強さの中では、文字数の均等さを手掛かりに、結合しても最も偏りが小さくなる
 * （結合後が最短の）隣接ペアから順にまとめる。
 */
function mergeTextChunks(textChunks: TextChunk[], targetCount: number): string[] {
  const merged = [...textChunks];

  while (merged.length > targetCount) {
    // 弱い区切りが残っていれば、その中から選ぶ
    const hasWeak = merged.slice(0, -1).some((chunk) => !chunk.strong);
    let bestIndex = 0;
    let bestLength = Infinity;

    for (let i = 0; i + 1 < merged.length; i += 1) {
      if (hasWeak && merged[i]!.strong) continue;
      const length = [...merged[i]!.text].length + [...merged[i + 1]!.text].length;
      if (length < bestLength) {
        bestLength = length;
        bestIndex = i;
      }
    }

    merged.splice(bestIndex, 2, {
      text: merged[bestIndex]!.text + merged[bestIndex + 1]!.text,
      // 結合後の直後の区切りは、後ろのチャンクのものを引き継ぐ
      strong: merged[bestIndex + 1]!.strong,
    });
  }

  return merged.map((chunk) => chunk.text);
}

/**
 * 音声側の発話区間と文字側のチャンクを対応付ける。
 *
 * 個数が食い違う場合は、多い側を少ない側の個数へ統合してから 1 対 1 に対応付ける。
 * 先頭から順に対応付けて余りを最終チャンクへ吸収する方式では、読点でない pau が
 * 境界として採用され、表示が音声から大きくずれるため。
 */
export function buildAlignment(text: string, lab: LabFile): Alignment {
  const normalizedText = text.trim();
  const textChunks = splitTextIntoChunks(normalizedText);
  const segments = lab.segments;

  // どちらかが空なら、全体を 1 チャンクとして時間比例で送る
  if (textChunks.length === 0 || segments.length === 0) {
    const end = lab.duration > 0 ? lab.duration : 1;
    const charEnd = [...normalizedText].length;
    return {
      text: normalizedText,
      chunks: [
        {
          start: 0,
          end,
          charStart: 0,
          charEnd,
          parts: [{ start: 0, end, charStart: 0, charEnd }],
        },
      ],
    };
  }

  const pairCount = Math.min(textChunks.length, segments.length);
  const pairedSegments = mergeSegments(segments, pairCount);
  const pairedTextChunks = mergeTextChunks(textChunks, pairCount);

  const chunks: AlignedChunk[] = [];
  let charCursor = 0;

  for (let i = 0; i < pairCount; i += 1) {
    const parts = pairedSegments[i]!;
    const chunkText = pairedTextChunks[i]!;
    const charCount = [...chunkText].length;
    const charEnd = charCursor + charCount;

    chunks.push({
      start: parts[0]!.start,
      end: parts.at(-1)!.end,
      charStart: charCursor,
      charEnd,
      parts: distributeChars(parts, charCursor, chunkText),
    });
    charCursor = charEnd;
  }

  return { text: normalizedText, chunks };
}

/**
 * チャンクの文字を、内部の発話区間へ配分する。
 *
 * 配分は各区間の発話時間の比で行う（無音は含めない）。区間をまたぐ長さの
 * 偏りを吸収するためで、均等に割ると、短く発話される区間で文字が先行する。
 * 読まない文字（重み 0）は時間を配分せず、開き括弧は直後の文字、それ以外は
 * 直前の文字と同じ区間に入れる。
 *
 * 端数は切り捨てで積み上げ、最後の区間へ寄せる。文字数の総和は必ずチャンクの文字数に一致する。
 */
function distributeChars(parts: SpeechSegment[], charStart: number, text: string): AlignedPart[] {
  const chars = [...text];
  const weights = chars.map(weightOf);
  const totalWeight = weights.reduce((sum, weight) => sum + weight, 0);
  const totalSpeech = parts.reduce((sum, part) => sum + (part.end - part.start), 0);
  const aligned: AlignedPart[] = [];
  let cursor = charStart;
  let consumed = 0;
  // 重みで配分する場合の、これまでに配った重みと、次に読む文字の位置
  let consumedWeight = 0;
  let position = 0;

  parts.forEach((part, index) => {
    const isLast = index === parts.length - 1;
    // 発話時間が 0 の異常データでは均等割りへ退避する
    const ratio = totalSpeech > 0 ? (part.end - part.start) / totalSpeech : 1 / parts.length;

    if (totalWeight === 0) {
      // 全文字が読まない文字: 重みでは配分できないので、文字数で均等に配分する
      const count = isLast ? chars.length - consumed : Math.floor(chars.length * ratio);
      aligned.push({ start: part.start, end: part.end, charStart: cursor, charEnd: cursor + count });
      cursor += count;
      consumed += count;
      return;
    }

    const targetWeight = isLast
      ? totalWeight
      : consumedWeight + Math.floor(totalWeight * ratio);
    const first = position;
    const shownAt = [0];
    while (position < chars.length) {
      const weight = weights[position]!;
      if (isLast || consumedWeight < targetWeight) {
        position += 1;
        consumedWeight += weight;
        if (weight > 0) {
          shownAt.push(position - first);
        } else if (shownAt.length > 1 && !OPEN_BRACKETS.test(chars[position - 1]!)) {
          // 直前の文字と同時に表示する文字
          shownAt[shownAt.length - 1] = position - first;
        }
      } else if (weight === 0 && !OPEN_BRACKETS.test(chars[position]!)) {
        // 直前の文字と同時に表示する文字
        position += 1;
        shownAt[shownAt.length - 1] = position - first;
      } else {
        break;
      }
    }

    // 重み付きの進み u のとき、u 番目の重みのある文字（とそれに続く読まない文字）まで表示する。
    // 区間に重みのある文字が無ければ、均等計算に任せる
    aligned.push({
      start: part.start,
      end: part.end,
      charStart: cursor,
      charEnd: cursor + (position - first),
      ...(shownAt.length > 1 ? { shownAt } : {}),
    });
    cursor += position - first;
  });

  return aligned;
}

/**
 * 音声を持たない問題のアライメントを組み立てる。
 *
 * 全文を 1 チャンク・1 パートとし、時間幅を「文字数 × 1 文字あたりの間隔」に取る。
 * これで visibleLength は経過時間に対して 1 文字ずつ等速に文字数を返す。
 *
 * 表示ロジックを音声あり/なしで二重化しないための合成である。visibleLength は
 * 「時刻 → 表示文字数」の純粋関数なので、Alignment さえ作れば呼び出し側は
 * 音声の有無を意識しなくてよい。専用の描画経路を作ると、freeze() による
 * 途中停止・全文表示・早押し時の文字数確定をすべて二重に実装することになる。
 *
 * 句読点でのウェイトは入れない。まず単純な等速で実用に足りるかを見る。
 */
export function buildUniformAlignment(text: string, charIntervalMs: number): Alignment {
  const normalizedText = text.trim();
  const charCount = [...normalizedText].length;

  if (charCount === 0) {
    return { text: normalizedText, chunks: [] };
  }

  // 間隔が不正でも表示は止めない。既定値へ落として送り続ける
  const interval = charIntervalMs > 0 ? charIntervalMs : DEFAULT_CHAR_INTERVAL_MS;
  const end = (charCount * interval) / 1000;

  return {
    text: normalizedText,
    chunks: [
      {
        start: 0,
        end,
        charStart: 0,
        charEnd: charCount,
        parts: [{ start: 0, end, charStart: 0, charEnd: charCount }],
      },
    ],
  };
}

/** サーバから間隔が届かなかった場合の既定値（ミリ秒/文字） */
const DEFAULT_CHAR_INTERVAL_MS = 120;

/**
 * アライメントの終端時刻（秒）。音声なし問題で「読み切った」判定に使う。
 * 音声ありでは <audio> の ended を使うため呼ばない。
 */
export function alignmentDuration(alignment: Alignment): number {
  return alignment.chunks.at(-1)?.end ?? 0;
}

/**
 * 再生位置 currentTime（秒）において表示すべき文字数を返す。
 *
 * 無音区間にいる場合は、直前に読み終えた位置を保つ。文字だけが先に進んで
 * 見えるのを防ぐため。これはチャンクの間だけでなく、チャンク内部に残った
 * 短い pau についても同じように扱う。
 */
export function visibleLength(alignment: Alignment, currentTime: number): number {
  const { chunks } = alignment;
  if (chunks.length === 0) return 0;

  const first = chunks[0]!;
  if (currentTime <= first.start) return 0;

  const last = chunks.at(-1)!;
  if (currentTime >= last.end) return last.charEnd;

  for (const chunk of chunks) {
    if (currentTime >= chunk.end) continue;

    // チャンク間の無音区間にいる: 直前のチャンクまで表示した状態で待つ
    if (currentTime < chunk.start) return chunk.charStart;

    for (const part of chunk.parts) {
      if (currentTime >= part.end) continue;

      // チャンク内部の無音区間にいる: 直前の区間まで表示した状態で待つ
      if (currentTime < part.start) return part.charStart;

      const span = part.end - part.start;
      if (span <= 0) return part.charEnd;

      const progress = (currentTime - part.start) / span;
      if (part.shownAt !== undefined) {
        // 重み付き: 読まない文字は時間を使わず、隣の文字と同時に出る
        const units = Math.floor(progress * (part.shownAt.length - 1));
        return part.charStart + part.shownAt[units]!;
      }
      const charCount = part.charEnd - part.charStart;
      return part.charStart + Math.floor(progress * charCount);
    }

    return chunk.charEnd;
  }

  return last.charEnd;
}

/** 表示すべき文字数ぶんだけ切り出す。サロゲートペアを壊さないよう配列経由で扱う */
export function visibleText(alignment: Alignment, currentTime: number): string {
  const length = visibleLength(alignment, currentTime);
  return [...alignment.text].slice(0, length).join('');
}
