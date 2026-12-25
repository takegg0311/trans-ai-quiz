/**
 * 司会者のスマホ用エントリ。投影の App は流用しない。
 *
 * 投影の App は音声・文字送り・AI の判定（useAiPlayer）を抱えている。スマホで
 * 同じものを開くと、AI が 2 か所から押されてしまう。ここは進行操作と表示だけを持つ。
 *
 * Cookie と GET /api/controller/session だけに依存し、クラウド版固有の前提は持たない。
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { cloudRequest } from '../lib/cloud';
import { useConnection } from '../lib/useConnection';
import { useWakeLock } from '../lib/useWakeLock';
import type { RoomStateMessage, ServerMessage } from '../protocol';
import { ControllerView } from './ControllerView';

type Gate = 'checking' | 'ok' | 'invalid';

const INVALID_MESSAGE = '投影の「スマホ操作」から QR を出し直して接続してください。';

export function ControllerApp() {
  const [gate, setGate] = useState<Gate>('checking');
  // StrictMode の effect 二重実行で、使い捨てトークンを 2 回送らない
  const started = useRef(false);

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    void (async () => {
      const url = new URL(window.location.href);
      const token = url.searchParams.get('pair');
      try {
        if (token !== null) {
          const response = await cloudRequest('/api/controller/session', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ token }),
          });
          // トークンは 1 回しか使えない。リロードで再送しないよう、成否に関わらず URL から消す
          url.searchParams.delete('pair');
          window.history.replaceState(null, '', url.pathname + url.search);
          setGate(response.ok ? 'ok' : 'invalid');
          return;
        }
        // WebSocket を開く前に確かめる。accept 前の 4403 はブラウザには 1006 として
        // 届き、useConnection が再接続を続けてしまうため
        const response = await fetch('/api/controller/session');
        setGate(response.ok ? 'ok' : 'invalid');
      } catch {
        setGate('invalid');
      }
    })();
  }, []);

  if (gate === 'checking') return <main className="controller"><p>接続しています…</p></main>;
  if (gate === 'invalid') return <Invalid />;
  return <Session />;
}

function Invalid() {
  return (
    <main className="controller">
      <p role="alert" className="host-error">{INVALID_MESSAGE}</p>
    </main>
  );
}

function Session() {
  const [state, setState] = useState<RoomStateMessage | null>(null);
  const [revoked, setRevoked] = useState(false);

  const handleMessage = useCallback((message: ServerMessage) => {
    if (message.type === 'room_state') setState(message);
    // OFF にされた・別のスマホに切り替わった・大会が終わった
    else if (message.type === 'error' && (message.code === 'forbidden' || message.code === 'ended')) {
      setRevoked(true);
    }
  }, []);

  const { status, send } = useConnection({ role: 'controller', onMessage: handleMessage });
  useWakeLock(!revoked);

  const roundId = state?.round_id ?? 0;

  useEffect(() => {
    if (status === 'ended') setRevoked(true);
  }, [status]);

  if (revoked) return <Invalid />;

  return (
    <ControllerView
      state={state}
      connected={status === 'open'}
      onStart={() => send({ type: 'start_question' })}
      onTimeUp={() => send({ type: 'time_up', round_id: roundId })}
      onJudge={(correct) => send({ type: 'judge', round_id: roundId, correct })}
      onRelease={() => send({ type: 'release', round_id: roundId })}
      onContinue={() => send({ type: 'continue_reading', round_id: roundId })}
      onNext={() => send({ type: 'next' })}
      onResume={() => send({ type: 'resume' })}
    />
  );
}
