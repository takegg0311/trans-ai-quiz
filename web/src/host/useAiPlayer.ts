/**
 * AI 参加者の制御。出題者フロントに置く。
 *
 * サーバは文字位置を持たない（room.py は「早押しを受け付けてよいか」
 * 「正解を出してよいか」を決めるためだけに存在する）。Jev の判定には
 * 「今何文字目か」が要るため、既にそれを持っている出題者フロントで行う。
 *
 * 流れ:
 *   読み上げ中 → Jev が確定ポイントと判断 → ai_buzz をサーバへ
 *   → buzz_accepted で読み上げが止まる → 止まった位置までの問題文を
 *     3 モデルへ並列送信（answer） → 合議 → ai_answer をサーバへ
 *
 * 判定（正誤）はここでは行わない。出題者が check で正解を確認してから
 * judge を押す。合議が固まった瞬間に判定すると、投影を見ている全員へ
 * 「正解はこれです。AI の回答はこれでした」と見せる間が無くなる。
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import {
  canSettleEarly,
  decideConsensus,
  describeConsensus,
  type Consensus,
  type ModelAnswer,
} from '../lib/consensus';
import { decide } from '../lib/decision';
import { checkHealth as checkJudgeHealth, judge as judgePartial } from '../lib/judge';
import { checkHealth as checkLlmHealth, predict, type PredictResult } from '../lib/llm';
import type { AiModelAnswerView, ClientMessage } from '../protocol';

/**
 * 対決の相手。画面からは選べない。
 * 毎回同じ相手にすることで勝敗の比較が成立する。
 */
export const OPPONENTS: { vendor: string; model: string; label: string }[] = [
  { vendor: 'anthropic', model: 'claude-sonnet-5', label: 'Claude' },
  { vendor: 'google', model: 'gemini-3.7-flash', label: 'Gemini' },
  { vendor: 'xai', model: 'grok-4.3', label: 'Grok' },
];

/**
 * 直近の判定。数値をそのまま持つ。
 *
 * 文字列に畳んでしまうと画面側でバー表示に使えない。どう見せるかは
 * 画面の都合なので、ここでは観測値と理由を分けて渡す。
 */
export type AiJudgement = {
  /** 判定時点の文字数 */
  chars: number;
  buzz: number | null;
  parallel: number | null;
  asking: number | null;
  /** 押した／押さなかった理由 */
  reason: string;
  press: boolean;
};

export type AiReadiness = {
  /** 判定 API が使えるか。これが false なら自動早押ししない */
  judge: boolean;
  /** 既定 provider の id（表示用） */
  provider: string;
  /** 既定 provider の model（表示用） */
  model: string;
  /** 使えない理由。health の reason */
  reason?: string;
  /** 3 モデルすべてが使えるか。false でも早押しはする（回答できないだけ） */
  llm: boolean;
  /**
   * 読み切り後、AI が回答に踏み切るまでの待ち時間（ミリ秒）。
   *
   * 読み切っても早押しは締め切られない（締め切るのは出題者の time_up）。
   * その間 AI が即座に押すと人間が考える間が無くなるため、待たせる。
   * 0 なら読み切りと同時に押す。サーバの AI_READING_ENDED_DELAY_MS から来る。
   */
  readingEndedDelayMs: number;
};

type Props = {
  /** サーバへメッセージを送る */
  send: (message: ClientMessage) => void;
  /** 現在の round_id。世代管理に使う */
  roundId: number;
  /**
   * 今サーバが出題している問題の id（room_state 由来）。
   * フロントが読み込み中の問題ではなく、**サーバが出題中のもの**を渡す。
   */
  questionId: string | null;
};

export function useAiPlayer({ send, roundId, questionId }: Props) {
  const [enabled, setEnabled] = useState(false);
  const [answerPending, setAnswerPending] = useState(false);
  const answerGenerationRef = useRef(0);
  const [readiness, setReadiness] = useState<AiReadiness>({
    judge: false,
    provider: '',
    model: '',
    llm: false,
    readingEndedDelayMs: 0,
  });
  /** 直近の判定。押した理由を出題者が確認するために持つ */
  const [lastJudgement, setLastJudgement] = useState<AiJudgement | null>(null);

  const sendRef = useRef(send);
  sendRef.current = send;
  const roundRef = useRef(roundId);
  roundRef.current = roundId;
  const enabledRef = useRef(enabled);
  useEffect(() => {
    enabledRef.current = enabled;
  }, [enabled]);

  /** 送信中かどうか。応答待ちの間に何本も投げない */
  const inFlightRef = useRef(false);
  /** 直近で送信した文字数。変化したときだけ送る */
  const lastSentRef = useRef(-1);
  /** このラウンドで、もう判定しない（AI が押した、または人間が押して止めた） */
  const pressedRef = useRef(false);
  /**
   * このラウンドで AI の押下が受理されたか。AI は一度押したラウンドで押し直さない
   * （不正解でも、解除されても）。サーバも同じ規則で拒否する（Room.ai_pressed）。
   * 人間に押されて止めただけなら立たない
   */
  const ownPressRef = useRef(false);
  /**
   * ai_buzz を送って受理を待っている押下。受理されたら answer で回答を始める。
   * 人間が先に押して弾かれた場合は、受理が来ないまま reset で捨てる
   */
  const awaitingRef = useRef<{ round: number; questionId: string } | null>(null);
  /** 疎通確認の世代。古い結果で新しい結果を上書きしない */
  const healthGenerationRef = useRef(0);
  /**
   * 今サーバが出題している問題の id。押す直前に、判定に使った問題と
   * 一致するかを確かめるために使う。
   *
   * roundId だけでは足りない。新しいラウンドが始まった直後は roundId が
   * 先に更新され、問題の読み込み（.lab の取得）が追いつく前に feed が
   * 走りうる。そのとき渡ってくるのは前問の本文である。
   *
   * **feed の引数からではなく、room_state から入れること。**
   * feed が書き込むと自分自身と比べるだけになり、防御にならない。
   */
  const currentQuestionRef = useRef<string | null>(null);
  currentQuestionRef.current = questionId;

  const refresh = useCallback(async () => {
    healthGenerationRef.current += 1;
    const generation = healthGenerationRef.current;

    const [judgeHealth, providers] = await Promise.all([
      checkJudgeHealth(),
      checkLlmHealth(),
    ]);

    if (healthGenerationRef.current !== generation) return;

    const llmReady =
      providers !== null &&
      OPPONENTS.every((opponent) =>
        providers.some(
          (provider) =>
            provider.vendor === opponent.vendor &&
            provider.available &&
            provider.models.includes(opponent.model),
        ),
      );

    setReadiness({
      judge: judgeHealth !== null && judgeHealth.available,
      provider: judgeHealth?.provider ?? '',
      model: judgeHealth?.model ?? '',
      reason: judgeHealth?.reason,
      llm: llmReady,
      readingEndedDelayMs: judgeHealth?.readingEndedDelayMs ?? 0,
    });
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  /** ラウンドが変わったら状態を捨てる */
  const reset = useCallback(() => {
    answerGenerationRef.current += 1;
    setAnswerPending(false);
    inFlightRef.current = false;
    lastSentRef.current = -1;
    pressedRef.current = false;
    ownPressRef.current = false;
    awaitingRef.current = null;
    setLastJudgement(null);
  }, []);

  /** 人間が先に押した場合など、これ以上判定しない */
  const stop = useCallback(() => {
    pressedRef.current = true;
  }, []);

  /** AI の押下が受理された。このラウンドでは、以後 AI は押し直さない */
  const markOwnPress = useCallback(() => {
    ownPressRef.current = true;
    pressedRef.current = true;
  }, []);

  /**
   * 人間の回答権が外れて読み上げが再開した。判定を再開する。
   *
   * 人間の不正解で継続したとき（司会者の「再開」の後）と、人間の回答権を解除して
   * 続けるときに呼ぶ。AI が押したラウンドでは何もしない。
   */
  const resume = useCallback(() => {
    if (ownPressRef.current) return;
    pressedRef.current = false;
  }, []);

  /**
   * 3 モデルへ並列送信し、合議が固まったらサーバへ送る。
   *
   * 多数決が覆らなくなった時点で打ち切る。早押しでは回答までの速さも
   * 勝敗に関わるため、結果が決まっている応答を待たない。
   * 遅れて届いた応答は送信済みの結果を変えない。
   */
  const runAnswer = useCallback(
    (partialText: string, round: number, questionId: string) => {
      const generation = ++answerGenerationRef.current;
      setAnswerPending(true);
      let completed = 0;
      const answers: (ModelAnswer | null)[] = OPPONENTS.map(() => null);
      /** 確定した合議。以降に届いた応答では書き換えない */
      let settled: Consensus | null = null;

      OPPONENTS.forEach((opponent, index) => {
        void predict(opponent.vendor, opponent.model, partialText, false).then(
          (result: PredictResult) => {
            if (generation !== answerGenerationRef.current) return;
            completed += 1;
            if (completed === OPPONENTS.length) setAnswerPending(false);
            // 次の問題へ進んだ後に届いた応答は捨てる
            if (roundRef.current !== round) return;
            if (questionId !== currentQuestionRef.current) return;

            answers[index] = {
              vendor: opponent.vendor,
              model: opponent.model,
              result,
            };

            if (settled === null) {
              const arrived = answers.filter(
                (answer): answer is ModelAnswer => answer !== null,
              );
              if (!canSettleEarly(arrived, OPPONENTS.length)) return;
              settled = decideConsensus(arrived);
            }

            // 確定後に届いた応答でも送り直す。**合議の結果は変えず**、
            // モデルごとの回答だけを最新にするため。早期確定で打ち切ると
            // 3 モデル目が投影に「応答なし」のまま残ってしまう。
            sendRef.current({
              type: 'ai_answer',
              round_id: round,
              answer: settled.answer,
              reason: describeConsensus(settled),
              models: toModelViews(answers),
              // 予測文のうち読み上げ済みの部分を見分けるため、送った文そのものを載せる
              read_text: partialText,
            });
          },
        );
      });
    },
    [],
  );

  /**
   * 読み上げ済みの問題文を評価する。表示文字数が変わるたびに呼ぶ。
   *
   * 送信は文字数の変化で駆動する。時間で回すと、無音区間や長音で同じ
   * 文字列を繰り返し投げることになる。
   */
  const feed = useCallback(
    (partialText: string, chars: number, questionId: string, force = false) => {
      if (!enabledRef.current || !readiness.judge) return;
      if (pressedRef.current) return;
      if (inFlightRef.current) return;
      // 読み切り後の 1 回だけは、同じ文字数でも送る（force）。
      // 読み上げ中に全文まで送り切っていると、ここが間引かれて
      // 「読み切り後の判定」が一度も走らないことがある。
      if (!force && (chars === lastSentRef.current || chars === 0)) return;
      if (chars === 0) return;

      lastSentRef.current = chars;
      inFlightRef.current = true;
      const round = roundRef.current;

      void judgePartial(partialText).then((result) => {
        // 次の問題へ進んだ後に届いた応答では押さない
        if (roundRef.current !== round) return;
        inFlightRef.current = false;

        if (result.status !== 'ok') return;

        const judgement = decide(partialText, result.buzz, result.asking);
        setLastJudgement({
          chars,
          buzz: result.buzz,
          parallel: result.parallel,
          asking: result.asking,
          reason: judgement.reason,
          press: judgement.press,
        });

        if (!judgement.press || pressedRef.current) return;
        // 送信後に AI を外されていれば押さない
        if (!enabledRef.current) return;
        // **判定に使った問題が今の問題と違えば押さない。**
        // 呼び出し側でも確かめているが、ここでも見る。押下は取り消せず、
        // 前問の文章で押すと「カンニング」に見える挙動になるため、
        // 条件の取りこぼしが一箇所で済まないようにしておく。
        if (questionId !== currentQuestionRef.current) return;

        pressedRef.current = true;
        awaitingRef.current = { round, questionId };
        sendRef.current({ type: 'ai_buzz', round_id: round, judged_length: chars });
        // ここでは回答を始めない。LLM へ渡すのは Jev が判断した文ではなく、
        // 受理されて読み上げが止まった位置までの文（answer で受け取る）
      });
    },
    [readiness.judge],
  );

  /**
   * AI の押下が受理された。読み上げを止めた位置までの問題文で回答を始める。
   *
   * readText は**実際に読み上げられた範囲**で、投影に出ている問題文と同じ。
   * Jev が判定に使った文ではない。判定から受理までの間も読み上げは進んでおり、
   * 人間が同じ位置で押した場合にも同じ範囲が聞こえている。AI にだけ狭い範囲を
   * 渡すと対決の条件が不利になる（jev-poc と同じ扱い）。
   */
  const answer = useCallback(
    (round: number, questionId: string, readText: string) => {
      const awaiting = awaitingRef.current;
      if (awaiting === null) return;
      // 押した問題と受理された問題が違えば回答しない
      if (awaiting.round !== round || awaiting.questionId !== questionId) return;
      awaitingRef.current = null;
      runAnswer(readText, round, questionId);
    },
    [runAnswer],
  );

  return {
    enabled,
    answerPending,
    setEnabled,
    readiness,
    lastJudgement,
    feed,
    answer,
    retryAnswer: (round: number, questionId: string, readText: string) => runAnswer(readText, round, questionId),
    reset,
    stop,
    resume,
    markOwnPress,
    refresh,
  };
}

/** 各モデルの応答を投影用の形へ写す */
function toModelViews(answers: (ModelAnswer | null)[]): AiModelAnswerView[] {
  return answers.flatMap((answer, index): AiModelAnswerView[] => {
    const opponent = OPPONENTS[index];
    if (opponent === undefined) return [];
    // まだ届いていない。失敗ではないので error にはしない
    if (answer === null) {
      return [{ label: opponent.label, answer: '', elapsed_ms: 0, pending: true }];
    }

    const { result } = answer;
    switch (result.status) {
      case 'ok':
        return [
          {
            label: opponent.label,
            answer: result.answer,
            elapsed_ms: result.elapsedMs,
            continuation: result.continuation,
          },
        ];
      case 'violation':
        return [
          {
            label: opponent.label,
            answer: '',
            elapsed_ms: result.elapsedMs,
            error: `違反: ${result.violation}`,
          },
        ];
      case 'error':
        return [
          {
            label: opponent.label,
            answer: '',
            elapsed_ms: result.elapsedMs,
            error: result.message,
          },
        ];
    }
  });
}
