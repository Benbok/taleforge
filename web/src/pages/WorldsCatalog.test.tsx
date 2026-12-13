import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import WorldsCatalog from './WorldsCatalog';

const calls: { path: string; body?: unknown }[] = [];
const baseEntries = [
  {
    version_id: 'imported:p1:2',
    project_id: 'p1',
    title: 'Колокол Стеклянной бухты',
    author_name: 'Arty',
    version: 2,
    published_at: '2026-10-27T10:00:00Z',
    public_summary: { title: 'Колокол Стеклянной бухты', intro: 'Гавань ждёт.', difficulty: 'hard' },
    cover_thumbnail_url: '/api/adventures/catalog/p1/cover/aw1/thumbnail',
    imported_adventure: true,
  },
  {
    version_id: 'imported:p2:1',
    project_id: 'p2',
    title: 'Туманный остров',
    author_name: 'root',
    version: 1,
    published_at: '2026-10-26T10:00:00Z',
    public_summary: { title: 'Туманный остров', intro: '', difficulty: 'normal' },
    imported_adventure: true,
  },
];
let entries = [...baseEntries];
let release: (() => void) | null = null;
let failFor: string | null = null;

vi.mock('../lib/api', () => ({
  ApiError: class ApiError extends Error {},
  getToken: () => 'token',
  api: async (path: string, init?: { body?: unknown }) => {
    calls.push({ path, body: init?.body });
    if (path === '/api/adventures/catalog') return entries;
    if (path.endsWith('/games')) {
      if (failFor && path.includes(failFor)) throw new Error('не удалось запустить мир');
      await new Promise<void>((resolve) => { release = resolve; });
      return { session_id: 'ss1', campaign_id: 'c1', project_id: 'p1', draft_id: 'd1', draft_revision: 2, url: '/c/c1' };
    }
    return [];
  },
}));

let client: QueryClient;
const fetched: string[] = [];
beforeEach(() => {
  entries = [...baseEntries];
  calls.length = 0; release = null; failFor = null; fetched.length = 0;
  vi.stubGlobal('fetch', vi.fn(async (url: string) => { fetched.push(url); return { ok: true, blob: async () => new Blob(['x']) } as Response; }));
  URL.createObjectURL = vi.fn(() => 'blob:cover');
  URL.revokeObjectURL = vi.fn();
});
afterEach(() => { cleanup(); client?.clear(); vi.unstubAllGlobals(); });

function show(isAdmin: boolean) {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/']}><Routes>
    <Route path='/' element={<WorldsCatalog isAdmin={isAdmin} />} />
    <Route path='/c/:id/manage' element={<h1>Кабинет</h1>} />
  </Routes></MemoryRouter></QueryClientProvider>);
}

it('показывает карточку каждого опубликованного мира v2 с автором и описанием', async () => {
  show(true);
  expect(await screen.findByText('Колокол Стеклянной бухты')).toBeDefined();
  expect(screen.getByText('Туманный остров')).toBeDefined();
  expect(screen.getByText('Гавань ждёт.')).toBeDefined();
  expect(screen.getByText(/Arty/)).toBeDefined();
});

it('отображает чип сложности кампании для каждого мира', async () => {
  show(true);
  expect(await screen.findByText('Высокая сложность')).toBeDefined();
  expect(screen.getByText('Обычная сложность')).toBeDefined();
});

it('кнопка запуска есть только у администратора', async () => {
  show(false);
  await screen.findByText('Колокол Стеклянной бухты');
  expect(screen.queryByRole('button', { name: 'Запустить' })).toBeNull();
});

it('запуск v2 открывает кабинет сессии, повторный клик не создаёт вторую игру', async () => {
  show(true);
  await screen.findByText('Колокол Стеклянной бухты');
  const [first] = screen.getAllByRole('button', { name: 'Запустить' });
  fireEvent.click(first);
  fireEvent.click(first);
  await waitFor(() => expect(release).not.toBeNull());
  release!();
  expect(await screen.findByRole('heading', { name: 'Кабинет' })).toBeDefined();
  const launches = calls.filter((c) => c.path === '/api/adventures/catalog/p1/games');
  expect(launches).toHaveLength(1);
  expect(Object.keys(launches[0].body as object)).toEqual(['request_key']);
});

it('ошибка прошлого запуска исчезает, когда запускают другой мир', async () => {
  failFor = 'p1';
  show(true);
  await screen.findByText('Колокол Стеклянной бухты');
  const [first, second] = screen.getAllByRole('button', { name: 'Запустить' });
  fireEvent.click(first);
  expect(await screen.findByRole('alert')).toBeDefined();
  fireEvent.click(second);
  await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
});

it('показывает миниатюру обложки только у мира, у которого она есть', async () => {
  show(true);
  expect(await screen.findAllByAltText('Обложка мира «Колокол Стеклянной бухты»')).toHaveLength(1);
  expect(screen.queryByAltText('Обложка мира «Туманный остров»')).toBeNull();
  expect(fetched).toEqual(['/api/adventures/catalog/p1/cover/aw1/thumbnail']);
});

it('пустой каталог объясняет, что миров v2 ещё нет', async () => {
  entries.length = 0;
  show(true);
  expect(await screen.findByText(/пока нет опубликованных миров/i)).toBeDefined();
});
