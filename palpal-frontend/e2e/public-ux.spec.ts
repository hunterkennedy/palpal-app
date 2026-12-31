import { expect, test, type Page } from '@playwright/test';

const hit = {
  id: '11111111-1111-1111-1111-111111111111',
  text: 'A transcript about history and podcasts.',
  word_count: 6,
  podcast_id: 'pal',
  podcast_name: 'PAL Podcast',
  source_name: 'youtube',
  site: 'youtube',
  episode_id: 'ep-1',
  episode_title: 'Episode One',
  video_id: 'vid123',
  publication_date: null,
  start_time: 65,
  end_time: 125,
  duration: 60,
  chunk_index: 0,
  start_formatted: '1:05',
  end_formatted: '2:05',
  start_minutes: 1,
};

async function mockPublicApis(page: Page) {
  await page.route(/\/api\/podcasts$/, route =>
    route.fulfill({
      json: [
        { id: 'pal', displayName: 'PAL Podcast', image: '', socialSections: [], enabled: true, order: 0 },
        { id: 'other', displayName: 'Other Show', image: '', socialSections: [], enabled: true, order: 1 },
      ],
    }),
  );
  await page.route(/\/api\/search-placeholders$/, route => route.fulfill({ json: [] }));
  await page.route(/\/api\/search\?/, route => {
    const query = new URL(route.request().url()).searchParams.get('q') ?? '';
    const noResults = query.includes('none');
    return route.fulfill({
      json: {
        hits: noResults ? [] : [hit],
        estimatedTotalHits: noResults ? 0 : 1,
        correctedQuery: null,
        relaxed: false,
      },
    });
  });
}

test('shared ?q= URLs auto-run, and Back restores the previous search', async ({ page }) => {
  await page.addInitScript(() => {
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: async () => {} },
      configurable: true,
    });
  });
  await mockPublicApis(page);
  await page.goto('/?q=history');

  const input = page.getByRole('searchbox', { name: 'Search transcripts' });
  await expect(input).toHaveValue('history');
  await expect(page.getByRole('heading', { name: 'Episode One' })).toBeVisible();
  await expect(page.getByText(/1 result/)).toBeVisible();
  await expect(page.getByText(/Search tip:/)).toHaveCount(0);

  const copyQuote = page.getByRole('button', { name: 'Copy quote from “Episode One”' });
  const quoteWidthBefore = (await copyQuote.boundingBox())!.width;
  await copyQuote.click();
  await expect(copyQuote.getByText('Copied!', { exact: true })).toBeVisible();
  const quoteWidthAfter = (await copyQuote.boundingBox())!.width;
  expect(Math.abs(quoteWidthAfter - quoteWidthBefore)).toBeLessThan(1);

  const share = page.getByRole('button', { name: 'Copy link to “Episode One” at 1:05' });
  const shareWidthBefore = (await share.boundingBox())!.width;
  await share.click();
  await expect(share.getByText('Link copied!', { exact: true })).toBeVisible();
  const shareWidthAfter = (await share.boundingBox())!.width;
  expect(Math.abs(shareWidthAfter - shareWidthBefore)).toBeLessThan(1);

  await input.fill('cats');
  await input.press('Enter');
  await expect(page).toHaveURL(/q=cats/);
  await expect(page.getByRole('heading', { name: 'Episode One' })).toBeVisible();

  await page.goBack();
  await expect(page).toHaveURL(/q=history/);
  await expect(input).toHaveValue('history');
  await expect(page.getByRole('heading', { name: 'Episode One' })).toBeVisible();
});

test('no-results state offers clear filters and search tips', async ({ page }) => {
  await mockPublicApis(page);
  await page.goto('/?q=none&podcasts=pal&dateRange=last_week');

  await expect(page.getByText(/No results found/)).toBeVisible();
  await expect(page.getByText(/Search tip:/)).toBeVisible();
  await expect(page.getByRole('link', { name: 'Search tips' }).last()).toHaveAttribute('href', '/about#search-tips');

  await page.getByRole('button', { name: 'Clear filters' }).click();
  await expect(page).not.toHaveURL(/podcasts=pal/);
  await expect(page).not.toHaveURL(/dateRange=last_week/);
  await expect(page.getByRole('button', { name: 'Clear filters' })).toHaveCount(0);
});

test('Saved page supports remove undo', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('palpal_saved_chunks', JSON.stringify([{
      id: '11111111-1111-1111-1111-111111111111',
      text: 'A saved transcript moment.',
      episode_title: 'Saved Episode',
      video_id: 'vid123',
      start_formatted: '1:05',
      end_formatted: '2:05',
      podcast_name: 'PAL Podcast',
      savedAt: Date.now(),
    }]));
  });
  await page.route(/\/api\/chunks\?/, route => route.fulfill({
    json: { chunks: [], hasMoreBefore: false, hasMoreAfter: false },
  }));

  await page.goto('/saved');
  await expect(page.getByRole('heading', { name: 'Saved Episode' })).toBeVisible();
  await page.getByRole('button', { name: /Remove .* from saved/ }).click();
  await expect(page.getByText('No saved chunks yet')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Undo', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Undo', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Saved Episode' })).toBeVisible();
});

test('public shell has landmarks, skip link, and keyboard shortcuts', async ({ page }) => {
  await page.goto('/');
  await expect(page.locator('main#main-content')).toBeVisible();
  await expect(page.getByRole('heading', { level: 1, name: 'Search podcast transcripts' })).toHaveCount(1);
  await expect(page.getByRole('link', { name: 'Skip to main content' })).toHaveAttribute('href', '#main-content');

  const input = page.getByRole('searchbox', { name: 'Search transcripts' });
  await page.keyboard.press('/');
  await expect(input).toBeFocused();

  // Typing switches into the compact results header; focus must stay in the input.
  await page.keyboard.type('cats');
  await expect(input).toBeFocused();
  await expect(input).toHaveValue('cats');
  await input.fill('');

  await page.getByText('Search every word of your favorite podcasts').click();
  await expect(input).not.toBeFocused();
  await page.keyboard.press('?');
  await expect(page.getByRole('dialog', { name: 'Keyboard shortcuts' })).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog', { name: 'Keyboard shortcuts' })).toHaveCount(0);
});
