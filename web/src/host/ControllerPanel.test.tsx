// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const toDataURL = vi.fn(async (_url: string) => 'data:image/png;base64,QR');
vi.mock('qrcode', () => ({ default: { toDataURL: (url: string) => toDataURL(url) } }));

import { ControllerPanel } from './ControllerPanel';
import { LocalSettings, requestLocalPairing } from './LocalSettings';

afterEach(() => { cleanup(); vi.restoreAllMocks(); toDataURL.mockClear(); });

describe('ControllerPanel', () => {
  it('props で渡されたペアリング API を呼び、返った URL で QR を出す', async () => {
    const requestPairing = vi.fn(async () => new Response(
      JSON.stringify({ url: 'http://192.0.2.1:8000/controller?pair=abc', expires_at: 1_800_000_000 })));
    render(<ControllerPanel enabled canEnable onToggle={() => {}} requestPairing={requestPairing} />);
    fireEvent.click(screen.getByRole('button', { name: /QR を表示/ }));
    await waitFor(() => expect(screen.getByAltText('スマホ接続用 QR コード')).toBeTruthy());
    expect(requestPairing).toHaveBeenCalledTimes(1);
    expect(toDataURL).toHaveBeenCalledWith('http://192.0.2.1:8000/controller?pair=abc');
  });

  it('API が失敗したらエラーを出す', async () => {
    const requestPairing = vi.fn(async () => new Response(JSON.stringify({ detail: 'スマホ操作が OFF です。' }), { status: 409 }));
    render(<ControllerPanel enabled canEnable onToggle={() => {}} requestPairing={requestPairing} />);
    fireEvent.click(screen.getByRole('button', { name: /QR を表示/ }));
    expect((await screen.findByRole('alert')).textContent).toBe('スマホ操作が OFF です。');
  });
});

describe('LocalSettings', () => {
  it('X-Host-Token を付けてペアリングを呼ぶ', async () => {
    const fetchMock = vi.fn(async () => new Response('{}'));
    vi.stubGlobal('fetch', fetchMock);
    await requestLocalPairing('secret');
    expect(fetchMock).toHaveBeenCalledWith('/api/controller/pairing',
      { method: 'POST', headers: { 'X-Host-Token': 'secret' } });
  });

  it('開閉と ON/OFF の通知ができる', () => {
    const onOpenChange = vi.fn();
    const onToggle = vi.fn();
    const { rerender } = render(<LocalSettings phase="idle" open={false} onOpenChange={onOpenChange}
      hostToken="t" controllerEnabled={false} onControllerToggle={onToggle} />);
    fireEvent.click(screen.getByRole('button', { name: 'スマホ操作' }));
    expect(onOpenChange).toHaveBeenCalledWith(true);
    rerender(<LocalSettings phase="idle" open onOpenChange={onOpenChange}
      hostToken="t" controllerEnabled={false} onControllerToggle={onToggle} />);
    fireEvent.click(screen.getByRole('checkbox'));
    expect(onToggle).toHaveBeenCalledWith(true);
    fireEvent.click(screen.getByRole('button', { name: '閉じる' }));
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it('出題中は ON にできない', () => {
    render(<LocalSettings phase="reading" open onOpenChange={() => {}}
      hostToken="t" controllerEnabled={false} onControllerToggle={() => {}} />);
    expect((screen.getByRole('checkbox') as HTMLInputElement).disabled).toBe(true);
  });
});
