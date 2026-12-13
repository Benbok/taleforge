import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import { useSession } from '../stores/session';
import InvitePage from './InvitePage';

const user = { id: 'u1', name: 'Игрок', platform_role: 'player' as const, menu_music: { enabled: false, volume: 0.2 } };
afterEach(() => { cleanup(); useSession.getState().signOut(); vi.unstubAllGlobals(); });

it.each(['accept', 'login', 'register'])('после приглашения открывает подготовку героя (%s)', async (flow) => {
  if (flow === 'accept') useSession.setState({ user });
  const calls: string[] = [];
  vi.stubGlobal('fetch', async (path: string) => {
    calls.push(path);
    const payloads: Record<string, unknown> = {
      '/api/invites/i1': { valid: true, campaign_name: 'Тест' },
      '/api/invites/i1/accept': { id: 'c1' },
      '/api/auth/login': { token: 'test', user },
      '/api/auth/register/i1': { token: 'test', user, campaign_id: 'c1' },
    };
    if (!(path in payloads)) throw new Error(`Unexpected ${path}`);
    return new Response(JSON.stringify(payloads[path]));
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={qc}><MemoryRouter initialEntries={['/invite/i1']}><Routes>
    <Route path='/invite/:token' element={<InvitePage />} />
    <Route path='/c/c1/hero' element={<h1>Подготовка героя</h1>} />
  </Routes></MemoryRouter></QueryClientProvider>);
  try {
    if (flow === 'accept') fireEvent.click(await screen.findByRole('button', { name: /как игрок/i }));
    else {
      if (flow === 'login') fireEvent.click(await screen.findByRole('tab', { name: 'Вход' }));
      fireEvent.change(await screen.findByLabelText('Имя исследователя'), { target: { value: user.name } });
      const password = screen.getByLabelText(/Пароль доступа/);
      fireEvent.change(password, { target: { value: 'password' } });
      fireEvent.submit(password.closest('form')!);
    }
    expect(await screen.findByRole('heading', { name: 'Подготовка героя' })).toBeTruthy();
    expect(calls.filter(path => path.endsWith('/accept'))).toHaveLength(flow === 'register' ? 0 : 1);
  } finally { cleanup(); qc.clear(); }
});
