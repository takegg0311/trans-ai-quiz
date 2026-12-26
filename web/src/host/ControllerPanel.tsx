/**
 * 「スマホ操作」欄。クラウド版の大会設定（TournamentSettings）とローカル版の
 * 設定モーダル（LocalSettings）で共有する。
 *
 * ON にすると、司会者のスマホから進行・正誤判定ができる。スマホは使い捨ての
 * トークンを載せた QR で組み付ける（5 分で失効、1 回だけ使える）。
 */
import { useEffect, useState } from 'react';
import QRCode from 'qrcode';
import { requireOk } from '../lib/cloud';

type Props = {
  enabled: boolean;
  /** ON にできるのは出題していないとき（idle / result / timeUp）だけ。OFF はいつでも */
  canEnable: boolean;
  onToggle: (enabled: boolean) => void;
  /**
   * ペアリング用の API を呼ぶ。クラウド版は主催者 Cookie（と X-Quiz-Request）、
   * ローカル版は X-Host-Token と、認証の仕方が違うので呼び出し側が渡す。
   * 応答は { url, expires_at }。
   */
  requestPairing: () => Promise<Response>;
};

type Pairing = { qr: string; expiresAt: number };

export function ControllerPanel({ enabled, canEnable, onToggle, requestPairing }: Props) {
  const [pairing, setPairing] = useState<Pairing | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  // OFF にしたら QR（ペアリング中のトークン）も捨てる。サーバ側でも捨てている
  useEffect(() => {
    if (!enabled) setPairing(null);
  }, [enabled]);

  const issue = async () => {
    setBusy(true);
    setError('');
    try {
      const response = await requireOk(await requestPairing());
      const { url, expires_at } = await response.json() as { url: string; expires_at: number };
      const qr = await QRCode.toDataURL(url, { width: 320, margin: 1, color: { dark: '#0d1117', light: '#ffffff' } });
      setPairing({ qr, expiresAt: expires_at });
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'QR を発行できませんでした。');
    } finally {
      setBusy(false);
    }
  };

  return (
    <fieldset className="controller-panel">
      <legend>スマホ操作</legend>
      <label>
        <input type="checkbox" checked={enabled} disabled={!enabled && !canEnable}
          onChange={event => onToggle(event.target.checked)} />
        司会者のスマホから進行・正誤判定する
      </label>
      {!enabled && !canEnable && <p>現在の問題を終了してから ON にしてください。</p>}
      {enabled && <>
        <p>ON の間、投影の進行ボタンは使えません。スマホが使えなくなったら OFF に戻してください。</p>
        <p>QR は投影に映らないよう、投影を始める前に、司会者 PC の上でスマホを接続してください。接続できるスマホは常に 1 台で、つなぎ直すと前の端末は外れます。</p>
        <button className="control" disabled={busy} onClick={() => void issue()}>
          {pairing === null ? 'スマホを接続する（QR を表示）' : 'QR を発行し直す'}
        </button>
        {pairing !== null && <>
          <img className="join-panel-qr" src={pairing.qr} alt="スマホ接続用 QR コード" />
          <p>この QR は 1 回だけ使えます。{new Date(pairing.expiresAt * 1000).toLocaleTimeString()} に失効します。</p>
        </>}
        {error && <p role="alert" className="host-error">{error}</p>}
      </>}
    </fieldset>
  );
}
