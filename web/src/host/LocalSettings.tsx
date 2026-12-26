/**
 * ローカル版の投影の「スマホ操作」設定モーダル。
 *
 * クラウド版の大会設定（TournamentSettings）と見た目を揃えるが、載せるのは
 * スマホ操作だけ。問題の差し替えと大会の終了はローカル版には無い。
 */
import { ControllerPanel } from './ControllerPanel';

type Props = {
  phase: string | undefined;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  hostToken: string;
  controllerEnabled: boolean;
  onControllerToggle: (enabled: boolean) => void;
};

/** ローカル版の主催者の認証は URL の HOST_TOKEN だけ。Cookie が無いのでヘッダで送る */
export function requestLocalPairing(hostToken: string): Promise<Response> {
  return fetch('/api/controller/pairing', { method: 'POST', headers: { 'X-Host-Token': hostToken } });
}

export function LocalSettings({ phase, open, onOpenChange, hostToken, controllerEnabled, onControllerToggle }: Props) {
  return <>
    <button className="control" onClick={() => onOpenChange(true)}>スマホ操作</button>
    {open && <div className="cloud-overlay"><section role="dialog" aria-modal="true" aria-labelledby="local-settings-title"
      className="cloud-dialog cloud-dialog-settings">
      <h2 id="local-settings-title">スマホ操作</h2>
      <div className="settings-body">
        <ControllerPanel enabled={controllerEnabled}
          canEnable={phase === undefined || phase === 'idle' || phase === 'result' || phase === 'timeUp'}
          onToggle={onControllerToggle}
          requestPairing={() => requestLocalPairing(hostToken)} />
      </div>
      <div className="settings-footer">
        <button className="control" onClick={() => onOpenChange(false)}>閉じる</button>
      </div>
    </section></div>}
  </>;
}
