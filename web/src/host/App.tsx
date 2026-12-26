/**
 * 出題者用の画面。スクリーン投影を想定している。
 *
 * この画面だけが音声を鳴らす。回答者の端末は無音。
 * 出題者の操作が起点になるので、ブラウザの自動再生ポリシーにも掛からない。
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { alignmentDuration, visibleLength } from '../lib/align';
import { playJingle } from '../lib/sound';
import { useConnection } from '../lib/useConnection';
import { AiAnswerView } from './AiAnswerView';
import { AiPanel } from './AiPanel';
import { useAiPlayer } from './useAiPlayer';
import type { ClientMessage, RoomStateMessage, ServerMessage } from '../protocol';
import { aiAnswerMode } from './aiAnswerMode';
import { decideReadingReturn } from './readingResume';
import { HostFooter } from './HostFooter';
import { JoinPanel } from './JoinPanel';
import { PlayerList } from './PlayerList';
import { QuestionView } from './QuestionView';
import { useQuestion } from './useQuestion';
import { TournamentSettings } from './CloudGate';
import { LocalSettings } from './LocalSettings';
import { RoundCompleteDialog } from './RoundCompleteDialog';

/** URL の ?token= から出題者用トークンを取る */
function hostTokenFromUrl(): string {
  return new URLSearchParams(window.location.search).get('token') ?? '';
}

export function App({ cloud = false, onEnded = () => {} }: { cloud?: boolean; onEnded?: () => void }) {
  const [state, setState] = useState<RoomStateMessage | null>(null);
  const [error, setError] = useState<string | null>(null);
  /** 一周完了モーダルから大会設定（差し替え欄）を開くための制御 */
  const [settingsOpen, setSettingsOpen] = useState(false);
  /** 音声の再生位置。requestAnimationFrame で更新し、文字送りを駆動する */
  const [currentTime, setCurrentTime] = useState(0);
  /** 早押し・読み切りで確定した表示文字数。null なら再生位置に追従する */
  const [frozenLength, setFrozenLength] = useState<number | null>(null);
  /**
   * 不正解の SE（wrong）が鳴っている間 true。鳴り終わってから問題音声を再開する
   * （出題時に set の後で読み上げを始めるのと同じ）。judged を伴わずに reading へ
   * 戻った場合（解除、再接続で取りこぼした場合）は待たない。
   */
  const [seWaiting, setSeWaiting] = useState(false);
  /** 投影 PC がまだ操作されていない。自動再生が拒否されうる */
  const [activated, setActivated] = useState(
    () => (navigator as Navigator & { userActivation?: { hasBeenActive: boolean } }).userActivation?.hasBeenActive ?? false,
  );
  /** このページで再生を始めた（始めようとした）ラウンド。buzzed の間に読み込んだ場合の復旧に使う */
  const playedRoundRef = useRef<number | null>(null);

  const audioRef = useRef<HTMLAudioElement | null>(null);
  const frameRef = useRef<number | null>(null);
  const hostToken = useRef(hostTokenFromUrl());

  /**
   * 音声なし問題の時計。
   *
   * <audio> が無いので currentTime を持てない。performance.now() を基準に、
   * 「開始時刻」と「停止時点までの経過秒」から現在位置を求める。
   * startedAt が null の間は止まっている（お手つき解除で再開できるよう、
   * 経過秒は保持したままにする）。
   */
  const silentClockRef = useRef<{ startedAt: number | null; elapsed: number }>({
    startedAt: null,
    elapsed: 0,
  });

  const question = useQuestion(state?.question ?? null);

  // 停止処理から参照するため、最新値を ref に持つ
  const questionRef = useRef(question);
  questionRef.current = question;
  /** ジングル中に押されたかどうか。await を跨いで再生を止めるために使う */
  const frozenRef = useRef(false);

  const stopTracking = useCallback(() => {
    if (frameRef.current !== null) {
      cancelAnimationFrame(frameRef.current);
      frameRef.current = null;
    }
  }, []);

  /**
   * 現在の再生位置（秒）。音声の有無で供給元が変わる。
   *
   * rAF 追跡・freeze()・読み切り判定はすべてこれを経由する。
   * 音声ありは <audio> の currentTime、音声なしは performance.now() 基準の経過秒。
   */
  const currentPosition = useCallback((): number => {
    const loaded = questionRef.current;
    if (loaded !== null && loaded.audioUrl === null) {
      const clock = silentClockRef.current;
      if (clock.startedAt === null) return clock.elapsed;
      return clock.elapsed + (performance.now() - clock.startedAt) / 1000;
    }
    return audioRef.current?.currentTime ?? 0;
  }, []);

  /** 音声なしの時計を先頭から動かす */
  const startSilentClock = useCallback(() => {
    silentClockRef.current = { startedAt: performance.now(), elapsed: 0 };
  }, []);

  /** 音声なしの時計を止める。経過秒は保持し、続きから再開できるようにする */
  const pauseSilentClock = useCallback(() => {
    const clock = silentClockRef.current;
    if (clock.startedAt === null) return;
    clock.elapsed += (performance.now() - clock.startedAt) / 1000;
    clock.startedAt = null;
  }, []);

  /** 音声なしの時計を、止めた位置から再開する */
  const resumeSilentClock = useCallback(() => {
    const clock = silentClockRef.current;
    if (clock.startedAt !== null) return;
    clock.startedAt = performance.now();
  }, []);

  /**
   * 音声と文字送りをその場で止める。
   *
   * 止めた時点で表示している問題文を返す（問題が未読み込みなら null）。
   * AI が押した場合は、これをそのまま LLM へ渡す。
   */
  const freeze = useCallback((): { questionId: string; text: string } | null => {
    const audio = audioRef.current;
    const loaded = questionRef.current;
    frozenRef.current = true;
    audio?.pause();
    pauseSilentClock();
    stopTracking();

    if (loaded === null) return null;
    const length = visibleLength(loaded.alignment, currentPosition());
    setFrozenLength(length);
    return { questionId: loaded.id, text: [...loaded.text].slice(0, length).join('') };
  }, [stopTracking, pauseSilentClock, currentPosition]);

  /** AI の判定停止。handleMessage から呼ぶため ref で持つ */
  const aiStopRef = useRef<() => void>(() => {});
  /** AI の押下が受理されたときの回答開始。handleMessage から呼ぶため ref で持つ */
  const aiAnswerRef = useRef<(round: number, questionId: string, readText: string) => void>(
    () => {},
  );
  /** AI の押下が受理されたことの記録（このラウンドでは AI は押し直さない） */
  const aiOwnPressRef = useRef<() => void>(() => {});
  /** 参加者一覧。buzz_accepted が AI のものかを見分けるため、最新値を ref に持つ */
  const sendMessageRef = useRef<(message: ClientMessage) => void>(() => {});
  const playersRef = useRef<RoomStateMessage['players']>([]);

  const handleOpen = useCallback((send: (message: ClientMessage) => void) => {
    send({ type: 'host_hello', host_token: hostToken.current });
  }, []);

  const handleMessage = useCallback(
    (message: ServerMessage) => {
      switch (message.type) {
        case 'room_state':
          // 不正解の後の再開待ちも止める。投影を再読み込みしたときに、待ち状態の
          // 問題を先頭から再生し始めないため
          if (message.paused || message.buzzed !== null || message.awaiting_resume === true) {
            freeze();
            aiStopRef.current();
          }
          playersRef.current = message.players;
          setState(message);
          break;

        case 'buzz_accepted': {
          // 誰かが押した。問題文と音声をその場で止める。
          // 押したフィードバックなので、鳴り終わりは待たない
          const frozen = freeze();
          void playJingle('buzz');
          // 人間が先に押した場合も含め、以降このラウンドでは判定しない
          aiStopRef.current();

          // AI が押した場合は、ここで止めた範囲を LLM へ渡して回答させる。
          // **Jev が判定に使った文ではない。** 判定から受理までの間も読み上げは
          // 進んでおり、投影にはその分まで出ている。人間が同じ位置で押した場合にも
          // 同じ範囲が聞こえているため、AI にだけ狭い範囲を渡すと条件が不利になる
          const isAi = playersRef.current.some(
            (player) => player.id === message.player_id && player.is_ai,
          );
          if (isAi) aiOwnPressRef.current();
          if (isAi && frozen !== null) {
            if (cloud) sendMessageRef.current({ type: 'ai_context', round_id: message.round_id, read_text: frozen.text });
            aiAnswerRef.current(message.round_id, frozen.questionId, frozen.text);
          }
          break;
        }

        case 'judged': {
          // 正誤の SE は、スマホからの判定でも投影で鳴らすため、サーバの判定で鳴らす
          const finished = playJingle(message.correct ? 'correct' : 'wrong');
          if (!message.correct) {
            setSeWaiting(true);
            void finished.then(() => setSeWaiting(false));
          }
          break;
        }

        case 'error':
          if (message.code === 'ended' || (cloud && message.code === 'forbidden')) {
            freeze();
            aiStopRef.current();
            onEnded();
          }
          setError(message.message);
          break;
      }
    },
    [freeze, cloud, onEnded],
  );

  const { status, send } = useConnection({ onOpen: handleOpen, onMessage: handleMessage, role: cloud ? 'host' : undefined });

  sendMessageRef.current = send;
  const paused = state?.paused === true;
  /** 不正解の後、司会者の「再開」を待っている */
  const awaitingResume = state?.awaiting_resume === true;
  const awaitingResumeRef = useRef(awaitingResume);
  awaitingResumeRef.current = awaitingResume;
  const controllerEnabled = state?.controller_enabled === true;
  const phase = state?.phase ?? 'idle';
  const roundId = state?.round_id ?? 0;

  const ai = useAiPlayer({ send, roundId, questionId: state?.question?.id ?? null });

  useEffect(() => {
    if (cloud && state?.ai_enabled !== undefined) ai.setEnabled(state.ai_enabled);
  }, [cloud, state?.ai_enabled, ai.setEnabled]);

  useEffect(() => {
    if (status !== 'open') { freeze(); ai.stop(); }
  }, [status, freeze, ai.stop]);

  /** 回答権を得ているのが AI か。AI の回答枠を出すかの判断に使う */
  const buzzedIsAi =
    state?.buzzed != null &&
    state.players.some((player) => player.id === state.buzzed?.player_id && player.is_ai);
  const aiMode = aiAnswerMode({ phase, buzzedIsAi, hasAnswer: state?.ai_answer != null });
  aiStopRef.current = ai.stop;
  aiAnswerRef.current = ai.answer;
  aiOwnPressRef.current = ai.markOwnPress;

  /** AI の参加を切り替える。参加させる側だけサーバへ登録を送る */
  const handleToggleAi = useCallback(
    (next: boolean) => {
      ai.setEnabled(next);
      // 参加を外しても Player は消さない。投影の一覧から名前が消えると、
      // 途中まで居た AI の戦績が追えなくなる（人間の切断と同じ扱い）
      if (cloud) send({ type: 'ai_toggle', enabled: next });
      else if (next) send({ type: 'ai_join', name: 'AI' });
    },
    [ai, send, cloud],
  );

  // 新しい問題が読み込まれたら、ジングルを鳴らしてから読み上げを始める
  const frozenLengthRef = useRef(frozenLength);
  frozenLengthRef.current = frozenLength;

  const questionId = question?.id ?? null;
  useEffect(() => {
    if (question === null || phase !== 'reading' || paused) return;
    // 不正解の後の再開待ちで読み込んだ（再読み込み・再接続）場合は始めない。
    // 再開の effect が、司会者の「再開」の後に先頭から再生する。
    // ref で見る: 依存に入れると、再開のたびに出題と同じ処理が走ってしまう
    if (awaitingResumeRef.current) return;

    const silent = question.audioUrl === null;
    const audio = audioRef.current;
    // 音声あり問題で <audio> がまだ無いなら、次のレンダリングを待つ。
    // 音声なしでは要素自体を描画しないので、null でも進める
    if (!silent && audio === null) return;

    let cancelled = false;
    // 再生を始めた記録。ジングルの完了を待たずに残す。reading に戻ったときの
    // 復旧（readingResume）が、この effect と二重に再生を始めないようにするため
    playedRoundRef.current = roundId;

    // 前問で確定した表示文字数はここで捨てる。ジングルの再生完了を待ってから
    // 捨てると、その間ずっと前問の文字数で固定されたままになり、
    // 読み上げが始まっても文字送りが動かない。
    if (audio !== null) audio.currentTime = 0;
    setCurrentTime(0);
    setFrozenLength(null);
    // 再開の effect は同じコミットで、この次に走る。state の更新はまだ反映されて
    // いないので、前問の停止位置を ref でも捨てておく。残っていると
    // 「止めた位置から再開」と解釈し、ジングルの間に問題音声を鳴らし始めて、
    // ジングルの後で先頭へ巻き戻してしまう
    frozenLengthRef.current = null;
    frozenRef.current = false;
    silentClockRef.current = { startedAt: null, elapsed: 0 };

    void (async () => {
      // ジングルは音声の有無に関わらず鳴らす。問題の読み上げ音声とは別物で、
      // 早押しのフィードバックとして要るため
      await playJingle('set');
      // ジングルの間に押されていたら始めない。
      // サーバは start_question の時点で早押しを受け付けている
      if (cancelled || frozenRef.current) return;

      if (silent) {
        startSilentClock();
        return;
      }
      if (audio === null) return;

      audio.currentTime = 0;
      await audio.play().catch((reason: unknown) => {
        console.warn('[host] 問題音声を再生できませんでした', reason);
      });
    })();

    return () => {
      cancelled = true;
    };
    // ラウンドが変われば鳴らし直す。phase の往復（お手つき解除）では鳴らさない。
    // questionId だけを見ていると、同じ問題を続けて出したときに再生位置が
    // 前回の終端のままになり、即座に読み切り扱いになる。
    // questionId も依存に残すのは、出題直後はまだ .lab の取得中で
    // question が null のことがあり、その回の effect は何もせず抜けるため。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [roundId, questionId, startSilentClock, paused]);

  // reading の間だけ再生位置を追い続ける
  useEffect(() => {
    if (phase !== 'reading' || question === null || paused) return;

    const audio = audioRef.current;

    const silent = question.audioUrl === null;
    const duration = alignmentDuration(question.alignment);

    const tick = () => {
      const at = currentPosition();
      setCurrentTime(at);

      // 音声なしは <audio> の ended が無いので、終端到達を自分で見る
      if (silent && duration > 0 && at >= duration) {
        stopTracking();
        pauseSilentClock();
        setFrozenLength([...question.text].length);
        send({ type: 'reading_ended', round_id: roundId });
        return;
      }

      frameRef.current = requestAnimationFrame(tick);
    };
    frameRef.current = requestAnimationFrame(tick);

    // 投影用のタブが背面に回るとブラウザが rAF を止め、文字送りだけが
    // 凍りつく（音声は鳴り続ける）。timeupdate は止まらないので保険に使う。
    // 精度は rAF に劣るが、表示が置き去りになるよりはよい。
    const handleTimeUpdate = () => {
      if (document.visibilityState === 'visible') return;
      const current = audioRef.current;
      if (current !== null) setCurrentTime(current.currentTime);
    };
    audio?.addEventListener('timeupdate', handleTimeUpdate);

    return () => {
      stopTracking();
      audio?.removeEventListener('timeupdate', handleTimeUpdate);
    };
  }, [
    phase,
    paused,
    question,
    roundId,
    send,
    stopTracking,
    currentPosition,
    pauseSilentClock,
  ]);

  /**
   * reading / readingEnded へ戻ったときの処理（解除・不正解からの継続・再接続）。
   * 何をするかは decideReadingReturn で決める。
   *
   * frozenLength は依存に含めない。読み切った直後（reading_ended の送信から
   * readingEnded に変わるまで）にも固定されるので、含めると終わった音声を
   * 再生し直してしまう。
   */
  useEffect(() => {
    const loaded = questionRef.current;
    if (loaded === null || state?.question?.id !== loaded.id) return;

    const fullLength = [...loaded.text].length;
    const action = decideReadingReturn({
      phase,
      paused,
      awaitingResume,
      waitingForSe: seWaiting,
      playedOnThisPage: playedRoundRef.current === roundId,
      frozen: frozenLengthRef.current !== null,
      fullyShown: frozenLengthRef.current !== null && frozenLengthRef.current >= fullLength,
    });
    const silent = loaded.audioUrl === null;
    const audio = audioRef.current;

    switch (action) {
      case 'show-full':
        setFrozenLength(fullLength);
        break;

      case 'start-over':
        // このページで一度も再生していない問題。ジングルは鳴らさず先頭から
        if (!silent && audio === null) break;
        playedRoundRef.current = roundId;
        frozenRef.current = false;
        frozenLengthRef.current = null;
        setFrozenLength(null);
        setCurrentTime(0);
        silentClockRef.current = { startedAt: null, elapsed: 0 };
        if (silent) {
          startSilentClock();
        } else if (audio !== null) {
          audio.currentTime = 0;
          void audio.play().catch((reason: unknown) => {
            console.warn('[host] 問題音声を再生できませんでした', reason);
          });
        }
        break;

      case 'resume':
        if (silent) {
          // 時計を先に動かしてから frozenLength を外す。順序が逆だと、
          // 追跡が再開するまでの 1 フレーム、currentTime が前問の値
          // （出題時に 0 へ戻したまま）で描画され、表示が一瞬巻き戻る。
          resumeSilentClock();
          setCurrentTime(currentPosition());
          setFrozenLength(null);
        } else if (audio !== null && audio.paused && !audio.ended) {
          setFrozenLength(null);
          frozenRef.current = false;
          void audio.play().catch(() => undefined);
        }
        break;

      case 'wait-resume':
      case 'wait-se':
      case 'none':
        break;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [phase, paused, roundId, awaitingResume, seWaiting, question?.id, state?.question?.id, resumeSilentClock, startSilentClock, currentPosition]);

  /**
   * 人間の回答権が外れて読み上げが再開したら、AI も判定を再開する。
   * 不正解の後は「再開」を押し、SE が終わってから。解除（release）はすぐ。
   * AI が押したラウンドでは再開しない（useAiPlayer が見る）。
   */
  useEffect(() => {
    if (paused || awaitingResume || seWaiting) return;
    if (phase === 'reading' || phase === 'readingEnded') ai.resume();
    // ai は毎回作り直される。必要なのは安定した resume だけ
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [phase, paused, awaitingResume, seWaiting, ai.resume]);

  /** 音声を有効にする。reading で問題音声が鳴っていなければ再生する */
  const handleUnlockAudio = useCallback(() => {
    setActivated(true);
    const audio = audioRef.current;
    if (phase !== 'reading' || paused || seWaiting || awaitingResume) return;
    if (audio === null || !audio.paused || audio.ended) return;
    void audio.play().catch((reason: unknown) => {
      console.warn('[host] 問題音声を再生できませんでした', reason);
    });
  }, [phase, paused, seWaiting, awaitingResume]);

  // 操作されたら「音声を有効にする」を引っ込める
  useEffect(() => {
    if (activated) return;
    const handle = () => setActivated(true);
    window.addEventListener('pointerdown', handle, { once: true });
    window.addEventListener('keydown', handle, { once: true });
    return () => {
      window.removeEventListener('pointerdown', handle);
      window.removeEventListener('keydown', handle);
    };
  }, [activated]);

  /** 押されないまま読み切った */
  const handleAudioEnded = useCallback(() => {
    if (question === null) return;
    stopTracking();
    setFrozenLength([...question.text].length);
    send({ type: 'reading_ended', round_id: roundId });
  }, [question, roundId, send, stopTracking]);

  const handleStart = useCallback(() => {
    setError(null);
    send({ type: 'start_question' });
  }, [send]);

  const handleTimeUp = useCallback(() => {
    send({ type: 'time_up', round_id: roundId });
  }, [roundId, send]);

  const handleCheck = useCallback(() => {
    send({ type: 'check', round_id: roundId });
  }, [roundId, send]);

  const handleJudge = useCallback(
    (correct: boolean) => {
      // SE はここでは鳴らさない。サーバからの judged を受けて鳴らす
      send({ type: 'judge', round_id: roundId, correct });
    },
    [roundId, send],
  );

  const handleRelease = useCallback(() => {
    send({ type: 'release', round_id: roundId });
  }, [roundId, send]);

  const handleNext = useCallback(() => {
    send({ type: 'next' });
  }, [send]);

  // 表示中の文字数。停止後は frozenLength で固定する
  const hasAlignment = question !== null && question.alignment.chunks.length > 0;
  const shownLength =
    question === null
      ? 0
      : (frozenLength ??
        (hasAlignment ? visibleLength(question.alignment, currentTime) : [...question.text].length));

  // ラウンドが変わったら AI の判定状態を捨てる
  useEffect(() => {
    ai.reset();
    // reset は安定した参照なので、ラウンドの変化だけで走らせる
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [roundId]);

  // 読み上げ中、表示文字数が変わるたびに Jev へ判定を投げる。
  // 時間ではなく文字数の変化で駆動するのは、無音区間や長音で同じ文字列を
  // 繰り返し投げないため。送信の間引きは useAiPlayer が行う。
  useEffect(() => {
    if (phase !== 'reading' || question === null || paused) return;

    // **今の問題が今のラウンドのものかを確かめる。**
    // 新しいラウンドが始まった直後は、phase と roundId だけが先に更新され、
    // question は前問のまま残る（useQuestion が .lab を非同期で取りに行く）。
    if (state?.question?.id !== question.id) return;

    // **AI に渡す文字数は shownLength から取らない。**
    // shownLength は投影の都合を含んでいる:
    //   - frozenLength … 前ラウンドの停止位置が、リセットされるまで残る
    //   - hasAlignment が false … .lab を読めないときは「全文」を出す
    // どちらも「読み上げがそこまで進んだ」という意味ではないため、そのまま
    // 渡すと開始直後に全文が飛び、AI がカンニングしたように即座に押す。
    //
    // 判定には再生位置から都度求めた値だけを使う。アライメントが無い間は
    // 進捗が分からないので、判定そのものを見送る。
    if (!hasAlignment) return;

    // **実際に読み上げが始まっているかを、再生の実体で確かめる。**
    // currentTime も frozenLength も「前ラウンドの値が残っている」窓がある
    // （どちらも問題の読み込み完了を待つ effect の中でリセットされるため）。
    // <audio> が再生中か、音声なし問題の時計が動いているかだけが、
    // 「今この問題の読み上げが進んでいる」ことの確かな根拠になる。
    const audio = audioRef.current;
    const silent = question.audioUrl === null;
    const playing = silent
      ? silentClockRef.current.startedAt !== null
      : audio !== null && !audio.paused;
    if (!playing) return;

    // 表示用の値ではなく、再生位置から都度求めた値を使う
    const heard = visibleLength(question.alignment, currentPosition());
    if (heard === 0) return;

    ai.feed([...question.text].slice(0, heard).join(''), heard, question.id);
    // ai 全体を依存に置くと毎フレーム実行される。必要なのは feed だけ
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [phase, paused, question, currentTime, hasAlignment, currentPosition, state?.question?.id, ai.feed]);

  // 読み切った後も早押しは締め切られない（締め切るのは出題者の time_up）。
  // 人間はこの間も押せるので、AI も押せないと対決として不公平になる。
  //
  // ただし即座に押させない。読み切りの直後は人間が考えている時間であり、
  // そこへ AI が割り込むと考える間が無くなる。待ち時間は
  // AI_READING_ENDED_DELAY_MS で変えられる（0 なら読み切りと同時）。
  useEffect(() => {
    if (phase !== 'readingEnded' || question === null || paused) return;
    if (state?.question?.id !== question.id) return;

    const timer = window.setTimeout(() => {
      // 読み切っているので全文を渡す。まだ読まれていない部分は無く、
      // 人間が聞いた範囲と同じであるため、カンニングにはあたらない
      const text = question.text;
      // force。読み上げ中に全文まで送っていると間引かれてしまう
      ai.feed(text, [...text].length, question.id, true);
    }, ai.readiness.readingEndedDelayMs);

    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [phase, paused, question, state?.question?.id, ai.feed, ai.readiness.readingEndedDelayMs]);

  if (!cloud && hostToken.current === '') {
    return (
      <main className="host">
        <p className="host-error">
          出題者用トークンがありません。サーバ起動時に表示された URL を開いてください。
        </p>
      </main>
    );
  }

  return (
    <main className="host">
      {question !== null && question.audioUrl !== null && (
        <audio
          ref={audioRef}
          src={question.audioUrl}
          onEnded={handleAudioEnded}
          preload="auto"
        />
      )}

      <section className="host-stage">
        {state?.buzzed != null ? (
          <div className="buzzed-banner" aria-live="assertive">
            <span className="buzzed-name">{state.buzzed.name}</span>
          </div>
        ) : null}

        <QuestionView
          text={question === null ? '' : [...question.text].slice(0, shownLength).join('')}
          // 全文を見せるのは、もう早押しを受け付けない段になってから
          fullText={
            phase === 'check' || phase === 'timeUp' || phase === 'result'
              ? (question?.text ?? '')
              : null
          }
          // 正解を出してよい phase かどうかはサーバが決める。
          // 送られてこない phase では answers が null になっている。
          // useQuestion は .lab の取得結果をキャッシュしていて phase の変化に
          // 追従しないので、room_state から直接読む
          answers={state?.question?.answers ?? null}
          judgement={state?.judgement ?? null}
        />

        {/* AI の回答は 2 段で出す（aiAnswerMode）。AI が押した buzzed の間は総合回答だけ、
            各モデルの回答は正解を出す phase で。サーバも同じ規則で絞って送ってくる。
            AI が回答権を持っていれば、合議が固まる前から枠を出す */}
        {aiMode.show && (
          <AiAnswerView
            answer={state?.ai_answer ?? null}
            pending={state?.ai_answer == null}
            summaryOnly={!aiMode.full}
          />
        )}
      </section>

      <aside className="host-side">
        {cloud && <TournamentSettings onEnded={onEnded} phase={state?.phase} paused={state?.paused}
          open={settingsOpen} onOpenChange={setSettingsOpen}
          controllerEnabled={controllerEnabled}
          onControllerToggle={enabled => send({ type: 'controller_toggle', enabled })} />}
        {!cloud && <LocalSettings phase={state?.phase} open={settingsOpen} onOpenChange={setSettingsOpen}
          hostToken={hostToken.current}
          controllerEnabled={controllerEnabled}
          onControllerToggle={enabled => send({ type: 'controller_toggle', enabled })} />}
        <JoinPanel />
        <PlayerList players={state?.players ?? []} buzzedId={state?.buzzed?.player_id ?? null} />

        <AiPanel
          enabled={ai.enabled}
          readiness={ai.readiness}
          lastJudgement={ai.lastJudgement}
          disabled={phase !== 'idle' && phase !== 'result'}
          onToggle={handleToggleAi}
          onRefresh={() => void ai.refresh()}
        />
      </aside>

      <HostFooter
        phase={phase}
        paused={paused}
        connected={status === 'open'}
        controllerEnabled={controllerEnabled}
        awaitingResume={awaitingResume}
        onContinue={() => send({ type: 'continue_reading', round_id: roundId })}
        needsAudioUnlock={controllerEnabled && !activated}
        showAiRetry={cloud && buzzedIsAi && state?.ai_answer == null && Boolean(state?.ai_read_text)}
        aiRetryDisabled={ai.answerPending || status !== 'open'}
        error={error}
        onUnlockAudio={handleUnlockAudio}
        onAiRetry={() => {
          if (question) ai.retryAnswer(roundId, question.id, state?.ai_read_text ?? '');
        }}
        onResume={() => send({ type: 'resume' })}
        onStart={handleStart}
        onTimeUp={handleTimeUp}
        onCheck={handleCheck}
        onJudge={handleJudge}
        onRelease={handleRelease}
        onNext={handleNext}
      />

      {state !== null && (
        <RoundCompleteDialog
          phase={state.phase} paused={state.paused ?? false}
          remaining={state.remaining_questions} total={state.total_questions}
          roundId={state.round_id} cloud={cloud} suppressed={settingsOpen}
          controllerEnabled={controllerEnabled}
          onRestart={handleStart} onReplace={() => setSettingsOpen(true)}
        />
      )}

      {/* 残り問題数。出題者が把握できればよいので、投影の邪魔にならない大きさで隅に置く */}
      {state !== null && state.total_questions > 0 && (
        <p className="host-remaining">
          残り {state.remaining_questions} / {state.total_questions}
        </p>
      )}
    </main>
  );
}
