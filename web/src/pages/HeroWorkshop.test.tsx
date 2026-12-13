import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import ConfirmDialog from '../components/ConfirmDialog';
import { answerConfirm } from '../components/confirmKit';
import LibraryHeroPage from './LibraryHeroPage';
import CampaignHeroPage from './CampaignHeroPage';

const description = { name: 'Ива', identity: 'Маг растений', appearance: '', personality: '', capabilities: 'Лозы' };
const abilities = { str: '8', dex: '12', con: '14', int: '13', wis: '15', cha: '10' };
const explanations = { str: 'Слаба', dex: 'Координация', con: 'Походы', int: 'Знания', wis: 'Магия', cha: 'Общение' };
const equipment = {
  weapon: { kind: 'weapon', name: 'Посох травницы', description: 'Дорожный посох', reason: 'Для лесных походов', attack_ability: 'str', damage_dice: '1d6' },
  armor: { kind: 'armor', name: 'Стёганый жилет', description: 'Дорожная защита', reason: 'Для путешествий', defense_bonus: '1' },
};
const original = { id: 'lc1', name: 'Ива', revision: 1, level: '1', editable: true,
  sheet: { description, abilities, xp: '0', trained: [], rules_version: 'universal.v1' },
  derived: { hp_max: '24', ac: '13', modifiers: { str: '-1', dex: '1', con: '2', int: '1', wis: '2', cha: '0' },
    energy_max: { str: '18', dex: '22', int: '23', wis: '25', cha: '20' } },
  hp: '24', energies: { str: '18', dex: '22', int: '23', wis: '25', cha: '20' }, equipment: [], learned_abilities: [] };
const clients: QueryClient[] = [];
const response = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status });

it.each([false, true])('creates equipment images on the campaign hero page using inventory IDs (materialized=%s)', async (materialized) => {
  const createUrl = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:campaign-gear');
  const revokeUrl = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
  let generated = false;
  const inventory = [
    { ...equipment.weapon, id: 'en_bow' },
    { ...equipment.armor, id: 'en_armor' },
  ];
  const hero = { ...original, id: 'ch1', seat_id: 'seat', status: 'approved',
    equipment: materialized ? inventory : [equipment.weapon, equipment.armor], combat: { inventory } };
  const requests: string[] = [];
  vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
    if (url === '/api/campaigns/c') return response({ id: 'c', name: 'Стол', my_seat_id: 'seat', my_role: 'player' });
    if (url === '/api/campaigns/c/characters') return response([hero]);
    if (url === '/api/campaigns/c/characters/ch1') return response(hero);
    if (url === '/api/me/characters') return response([]);
    if (url === '/api/campaigns/c/characters/ch1/items/en_bow/artwork') {
      if (init?.method === 'POST') { generated = true; requests.push(url); }
      return response({ status: generated ? 'ready' : 'idle', enabled: true, can_generate: !generated,
        can_regenerate: false, image_url: generated ? '/gear-original' : null,
        thumbnail_url: generated ? '/gear-small' : null, error: null });
    }
    if (url === '/api/campaigns/c/characters/ch1/items/en_armor/artwork') {
      return response({ status: 'ready', enabled: true, can_generate: false, can_regenerate: false,
        image_url: '/armor-original', thumbnail_url: '/armor-small', error: null });
    }
    if (url === '/gear-small' || url === '/armor-small') return new Response(new Blob(['image']));
    return response(null);
  });
  try {
    open('/c/c/hero');
    fireEvent.click(await screen.findByText('Посох травницы'));
    fireEvent.click(screen.getByText('Стёганый жилет'));
    fireEvent.click(await screen.findByRole('button', { name: 'Создать изображение Посох травницы' }));
    expect(await screen.findByRole('img', { name: 'Предмет «Посох травницы»' })).toBeTruthy();
    expect(await screen.findByRole('img', { name: 'Предмет «Стёганый жилет»' })).toBeTruthy();
    expect(requests).toEqual(['/api/campaigns/c/characters/ch1/items/en_bow/artwork']);
  } finally { createUrl.mockRestore(); revokeUrl.mockRestore(); }
});

it('не показывает служебные инструкции как реплики мастера в сохранённой беседе', async () => {
  const draft = { id: 'hd1', revision: 2, status: 'questions', description,
    proposal: null, campaign_id: null, hero_id: null,
    transcript: [
      { role: 'system', content: 'Adapt only this campaign copy; preserve starting scores and equipment.' },
      { role: 'assistant', content: 'Как герой использует свои знания в этом мире?' },
    ] };
  vi.stubGlobal('fetch', async () => response(draft));
  open('/heroes/new?dialogue=hd1');
  expect(await screen.findByText('Как герой использует свои знания в этом мире?')).toBeTruthy();
  expect(screen.queryByText(/Adapt only this campaign copy/)).toBeNull();
});
function open(path = '/heroes/new') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } }); clients.push(qc);
  return render(<QueryClientProvider client={qc}><MemoryRouter initialEntries={[path]}><Routes>
    <Route path='/heroes/:hid' element={<LibraryHeroPage />} />
    <Route path='/c/:id/hero' element={<CampaignHeroPage />} />
    <Route path='/c/:id' element={<h1>Игровой стол</h1>} />
  </Routes></MemoryRouter><ConfirmDialog /></QueryClientProvider>);
}
afterEach(() => { cleanup(); clients.splice(0).forEach(q => q.clear()); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it('counts nonblank description fields without requiring optional details to start', async () => {
  vi.stubGlobal('fetch', async () => response([]));
  open();
  const progress = screen.getByRole('progressbar', { name: 'Заполненность описания' });
  const submit = screen.getByRole('button', { name: 'Обсудить с мастером' }) as HTMLButtonElement;
  expect(progress.getAttribute('aria-valuenow')).toBe('0');
  expect(submit.disabled).toBe(true);
  fireEvent.change(screen.getByLabelText('Имя героя'), { target: { value: '   ' } });
  expect(progress.getAttribute('aria-valuenow')).toBe('0');
  fireEvent.change(screen.getByLabelText('Кто ваш герой?'), { target: { value: 'Травница' } });
  expect(progress.getAttribute('aria-valuenow')).toBe('20');
  expect(submit.disabled).toBe(false);
  for (const label of ['Имя героя', 'Как он выглядит?', 'Какой у него характер?', 'Что он умеет?']) {
    fireEvent.change(screen.getByLabelText(label), { target: { value: 'Деталь' } });
  }
  expect(progress.getAttribute('aria-valuenow')).toBe('100');
  fireEvent.change(screen.getByLabelText('Кто ваш герой?'), { target: { value: ' ' } });
  expect(progress.getAttribute('aria-valuenow')).toBe('80');
  expect(submit.disabled).toBe(true);
  await screen.findByText('Каким будет ваш герой?');
});

it('offers field examples and expandable hints while preserving entered text', async () => {
  vi.stubGlobal('fetch', async () => response([]));
  open();
  const identity = screen.getByLabelText('Кто ваш герой?') as HTMLTextAreaElement;
  expect(identity.placeholder).toContain('Травница');
  expect(identity.getAttribute('aria-describedby')).toBeTruthy();
  fireEvent.change(identity, { target: { value: 'Мой собственный замысел' } });
  const hint = screen.getByText('Подсказка: кто ваш герой');
  fireEvent.click(hint);
  expect(hint.closest('details')?.open).toBe(true);
  expect(screen.getByText(/Начните с простой связки/)).toBeTruthy();
  expect(identity.value).toBe('Мой собственный замысел');
  expect(screen.getByRole('list', { name: 'Этапы создания героя' }).querySelector('[aria-current="step"]')?.textContent).toContain('Замысел');
  await screen.findByText('Каким будет ваш герой?');
});

it('confirms deleting only the selected saved draft and keeps it deleted after reopening', async () => {
  let drafts = [{ id: 'hd1', revision: 2, status: 'ready', description, campaign_id: null },
    { id: 'hd2', revision: 1, status: 'questions', description: { ...description, name: 'Бран' }, campaign_id: null }];
  const deleted: string[] = [];
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    if (path === '/api/hero-creation/dialogues' && init.method === 'GET') return response(drafts);
    if (path === '/api/hero-creation/dialogues/hd1?expected_revision=2' && init.method === 'DELETE') {
      deleted.push('hd1'); drafts = drafts.filter(d => d.id !== 'hd1');
      return new Response(null, { status: 204 });
    }
    throw new Error(`Unexpected ${init.method} ${path}`);
  });
  const page = open();
  const row = await screen.findByRole('article', { name: 'Черновик: Ива' });
  fireEvent.click(within(row).getByRole('button', { name: 'Удалить' }));
  answerConfirm('Отмена');
  expect(deleted).toEqual([]);
  fireEvent.click(within(row).getByRole('button', { name: 'Удалить' }));
  answerConfirm('Удалить черновик');
  await waitFor(() => expect(screen.queryByRole('article', { name: 'Черновик: Ива' })).toBeNull());
  expect(deleted).toEqual(['hd1']);
  expect(screen.getByRole('button', { name: 'Продолжить: Бран' })).toBeTruthy();
  page.unmount(); open();
  expect(await screen.findByRole('button', { name: 'Продолжить: Бран' })).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Продолжить: Ива' })).toBeNull();
});

it('deletes an opened draft and returns to the creation form', async () => {
  const draft = { id: 'hd1', revision: 2, status: 'ready', description, transcript: [],
    proposal: { abilities, explanations, equipment }, campaign_id: null, hero_id: null };
  let deleted = false;
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    if (path === '/api/hero-creation/dialogues/hd1' && init.method === 'GET') return response(draft);
    if (path === '/api/hero-creation/dialogues/hd1?expected_revision=2' && init.method === 'DELETE') {
      deleted = true; return new Response(null, { status: 204 });
    }
    if (path === '/api/hero-creation/dialogues') return response([]);
    throw new Error(`Unexpected ${init.method} ${path}`);
  });
  open('/heroes/new?dialogue=hd1');
  fireEvent.click(await screen.findByRole('button', { name: 'Удалить' }));
  answerConfirm('Удалить черновик');
  expect(await screen.findByRole('button', { name: 'Обсудить с мастером' })).toBeTruthy();
  expect(deleted).toBe(true);
  expect(screen.queryByRole('heading', { name: 'Беседа с мастером' })).toBeNull();
});

it('creates, previews manual and chat changes, confirms, and reloads the same hero', async () => {
  let card = structuredClone(original);
  const draft = { id: 'hd1', revision: 2, status: 'ready', description,
    proposal: { abilities, explanations, equipment }, transcript: [], campaign_id: null, hero_id: null };
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    const method = init.method;
    if (path === '/api/hero-creation/dialogues' && method === 'GET') return response([]);
    if (path === '/api/hero-creation/dialogues' || path === '/api/hero-creation/dialogues/hd1') return response(draft);
    if (path.endsWith('/hd1/confirm')) return response({ hero_id: 'lc1' });
    if (path === '/api/me/characters/lc1' && method === 'GET') return response(card);
    if (path === '/api/me/characters/lc1' && method === 'PATCH') {
      const body = JSON.parse(String(init.body));
      card = { ...card, revision: card.revision + 1, sheet: { ...card.sheet,
        description: { ...card.sheet.description, ...body.edit.description_patch }, abilities: body.edit.base_scores } };
      return response(card);
    }
    if (path.endsWith('/edit-proposals')) return response({ id: 'edit1', edit: { expected_revision: card.revision,
      description_patch: { ...card.sheet.description, name: 'Новая Ива' }, base_scores: card.sheet.abilities }, explanations });
    if (path.endsWith('/edit1/confirm')) {
      card = { ...card, name: 'Новая Ива', revision: card.revision + 1,
        sheet: { ...card.sheet, description: { ...card.sheet.description, name: 'Новая Ива' } } };
      return response(card);
    }
    throw new Error(`Unexpected ${method} ${path}`);
  });
  open();
  fireEvent.change(await screen.findByLabelText('Кто ваш герой?'), { target: { value: 'Маг растений' } });
  fireEvent.click(screen.getByRole('button', { name: 'Обсудить с мастером' }));
  expect(await screen.findByText('Слаба')).toBeTruthy();
  expect(screen.getByText('Посох травницы')).toBeTruthy();
  expect(screen.getByText('Стёганый жилет')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Подтвердить героя' }));
  expect(await screen.findByRole('heading', { name: 'Ива', level: 2 })).toBeTruthy();
  expect(within(screen.getByRole('heading', { name: 'Ива', level: 2 }).closest('header')!)
    .getByRole('button', { name: 'Создать портрет' })).toBeTruthy();
  expect(screen.queryByRole('spinbutton')).toBeNull();
  fireEvent.change(screen.getByLabelText('Как он выглядит?'), { target: { value: 'Зелёный плащ' } });
  fireEvent.change(screen.getByLabelText('Сила: значение'), { target: { value: '12' } });
  expect((screen.getByLabelText('Ловкость: значение') as HTMLSelectElement).value).toBe('8');
  fireEvent.click(screen.getByRole('button', { name: 'Предпросмотр правок' }));
  fireEvent.click(screen.getByRole('button', { name: 'Подтвердить правки' }));
  expect(await screen.findByText('Сохранено')).toBeTruthy();
  fireEvent.change(screen.getByLabelText('Правка через мастера'), { target: { value: 'Измени имя' } });
  fireEvent.click(screen.getByRole('button', { name: 'Предложить версию' }));
  expect(await screen.findByText('Новая Ива')).toBeTruthy();
  expect(card.name).toBe('Ива');
  fireEvent.click(screen.getByRole('button', { name: 'Подтвердить правки' }));
  expect(await screen.findByRole('heading', { name: 'Новая Ива', level: 2 })).toBeTruthy();
  cleanup(); open('/heroes/lc1');
  expect(await screen.findByRole('heading', { name: 'Новая Ива', level: 2 })).toBeTruthy();
  expect((screen.getByLabelText('Как он выглядит?') as HTMLTextAreaElement).value).toBe('Зелёный плащ');
});

it('keeps unsaved text when the server rejects a stale revision', async () => {
  vi.stubGlobal('fetch', async (_path: string, init: RequestInit) =>
    init.method === 'PATCH' ? response({ detail: 'Карточка изменилась' }, 409) : response(original));
  open('/heroes/lc1');
  fireEvent.change(await screen.findByLabelText('Как он выглядит?'), { target: { value: 'Мой черновик' } });
  fireEvent.click(screen.getByRole('button', { name: 'Предпросмотр правок' }));
  fireEvent.click(screen.getByRole('button', { name: 'Подтвердить правки' }));
  expect(await screen.findByRole('alert')).toHaveProperty('textContent', 'Карточка изменилась');
  expect((screen.getByLabelText('Как он выглядит?') as HTMLTextAreaElement).value).toBe('Мой черновик');
});

it('binds unsaved form values to their original revision across background refresh', async () => {
  let submittedRevision: number | null = null;
  vi.stubGlobal('fetch', async (_path: string, init: RequestInit) => {
    if (init.method === 'PATCH') {
      submittedRevision = JSON.parse(String(init.body)).edit.expected_revision;
      return response({ detail: 'Карточка изменилась' }, 409);
    }
    return response(original);
  });
  open('/heroes/lc1');
  fireEvent.change(await screen.findByLabelText('Как он выглядит?'), { target: { value: 'Мой черновик' } });
  await act(async () => { clients.at(-1)!.setQueryData(['library', 'lc1'], { ...original, name: 'Обновлённый образ', revision: 2 }); });
  await screen.findByRole('heading', { name: 'Обновлённый образ', level: 2 });
  fireEvent.click(screen.getByRole('button', { name: 'Предпросмотр правок' }));
  fireEvent.click(screen.getByRole('button', { name: 'Подтвердить правки' }));
  await screen.findByRole('alert');
  expect(submittedRevision).toBe(1);
  expect((screen.getByLabelText('Как он выглядит?') as HTMLTextAreaElement).value).toBe('Мой черновик');
});

it('starts a compatibility dialogue before adding the library copy', async () => {
  const writes: string[] = [];
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    if (init.method !== 'GET') writes.push(path);
    if (path === '/api/campaigns/c1') return response({ id: 'c1', name: 'Тест', ruleset_id: 'universal', my_seat_id: 's1', my_role: 'player' });
    if (path === '/api/me/characters') return response([original]);
    if (path === '/api/campaigns/c1/characters') return response([]);
    if (path === '/api/hero-creation/dialogues') return response([]);
    if (path.endsWith('/from-library/lc1/admission')) return response({ id: 'admission1' }, 201);
    if (path === '/api/hero-creation/dialogues/admission1') return response({ id: 'admission1', status: 'questions', revision: 1, description: original.sheet.description, transcript: [{ role: 'assistant', content: 'Как герой оказался здесь?' }], proposal: null });
    throw new Error(`Unexpected ${init.method} ${path}`);
  });
  open('/c/c1/hero');
  fireEvent.click(await screen.findByRole('button', { name: 'Ива: проверить совместимость' }));
  expect(await screen.findByText('Как герой оказался здесь?')).toBeTruthy();
  expect(writes).toEqual(['/api/campaigns/c1/characters/from-library/lc1/admission']);
});

it.each([false, true])('открывает стол только после успешного подтверждения (из библиотеки: %s)', async (fromLibrary) => {
  const draft = { id: 'hd1', revision: 2, status: 'ready', description, transcript: [],
    proposal: { abilities, explanations, equipment }, campaign_id: 'c1', hero_id: null };
  let admitted = false;
  let reject = true;
  vi.stubGlobal('fetch', async (path: string) => {
    if (path === '/api/campaigns/c1') return response({ id: 'c1', my_seat_id: 's1', my_role: 'player' });
    if (path === '/api/me/characters') return response([original]);
    if (path === '/api/campaigns/c1/characters') return response(admitted ? [{ id: 'ch1', status: 'approved', seat_id: 's1' }] : []);
    if (path === '/api/hero-creation/dialogues') return response(fromLibrary || admitted ? [] : [draft]);
    if (path.endsWith('/from-library/lc1/admission') || path.endsWith('/dialogues/hd1')) return response(draft);
    if (path.endsWith('/hd1/confirm')) {
      if (reject) return response({ detail: 'Вступление пока закрыто' }, 409);
      admitted = true;
      return response({ hero_id: 'ch1' });
    }
    throw new Error(`Unexpected ${path}`);
  });
  open('/c/c1/hero');
  if (fromLibrary) fireEvent.click(await screen.findByRole('button', { name: 'Ива: проверить совместимость' }));
  await screen.findByRole('region', { name: 'Предложение характеристик' });
  expect(screen.queryByRole('heading', { name: 'Игровой стол' })).toBeNull();
  const confirm = screen.getByRole('button', { name: 'Подтвердить и перейти к столу' });
  fireEvent.click(confirm);
  expect(await screen.findByRole('alert')).toHaveProperty('textContent', 'Вступление пока закрыто');
  expect(screen.queryByRole('heading', { name: 'Игровой стол' })).toBeNull();
  reject = false;
  fireEvent.click(confirm);
  expect(await screen.findByRole('heading', { name: 'Игровой стол' })).toBeTruthy();
  expect(admitted).toBe(true);
});

it('завершает сохранённое, но не законченное вступление с карточки героя', async () => {
  let pending = true;
  let resumed = false;
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    const hero = { ...original, id: 'ch1', status: 'approved', seat_id: 's1', combat: { inventory: [], admission_pending: pending } };
    if (path === '/api/campaigns/c1') return response({ id: 'c1', my_seat_id: 's1', my_role: 'player' });
    if (path === '/api/campaigns/c1/characters') return response([hero]);
    if (path === '/api/campaigns/c1/characters/ch1') return response(hero);
    if (path === '/api/me/characters') return response([]);
    if (path.endsWith('/ch1/resume-admission') && init.method === 'POST') {
      resumed = true;
      pending = false;
      return response({ ...hero, combat: { ...hero.combat, admission_pending: false } });
    }
    throw new Error(`Unexpected ${init.method} ${path}`);
  });
  open('/c/c1/hero');
  const resume = await screen.findByRole('button', { name: 'Завершить вступление' });
  expect(screen.queryByRole('link', { name: 'Перейти к столу' })).toBeNull();
  fireEvent.click(resume);
  expect(await screen.findByRole('heading', { name: 'Игровой стол' })).toBeTruthy();
  expect(resumed).toBe(true);
});
