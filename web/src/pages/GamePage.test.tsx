import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import { useGameSocket } from '../lib/useGameSocket';
import GamePage from './GamePage';

vi.mock('../lib/useGameSocket', () => ({ useGameSocket: vi.fn() }));
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.clearAllMocks(); });

it.each([
  ['player', 'lobby', [], true],
  ['player', 'lobby', [{ status: 'approved', seat_id: 'other' }], true],
  ['player', 'lobby', [{ status: 'approved', seat_id: 's1', combat: { admission_pending: true } }], true],
  ['player', 'lobby', [{ status: 'approved', seat_id: 's1' }], false],
  ['player', 'active', [{ status: 'dead', seat_id: 's1' }], false],
  ['player', 'ended', [], false],
  ['master', 'lobby', [], false],
] as const)('проверяет готовность до подключения к столу (%s, %s, %j)', async (role, status, heroes, redirected) => {
  vi.stubGlobal('fetch', async (path: string) => new Response(JSON.stringify(
    path === '/api/campaigns/c1' ? { my_role: role, my_seat_id: 's1', status }
      : path === '/api/campaigns/c1/characters' ? heroes
      : path.endsWith('/theme') ? { dark: {}, light: {}, fonts: {} } : [],
  )));
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  // The roster may still cache the empty slot, or a previously approved hero.
  qc.setQueryData(['characters', 'c1'], redirected ? [{ status: 'approved', seat_id: 's1' }] : []);
  render(<QueryClientProvider client={qc}><MemoryRouter initialEntries={['/c/c1']}><Routes>
    <Route path='/c/:id' element={<GamePage />} />
    <Route path='/c/:id/hero' element={<h1>Подготовка героя</h1>} />
  </Routes></MemoryRouter></QueryClientProvider>);
  try {
    if (redirected) {
      await screen.findByRole('heading', { name: 'Подготовка героя' });
      expect(useGameSocket).not.toHaveBeenCalled();
    } else {
      await vi.waitFor(() => expect(useGameSocket).toHaveBeenCalledWith('c1'));
    }
  } finally { cleanup(); qc.clear(); }
});
