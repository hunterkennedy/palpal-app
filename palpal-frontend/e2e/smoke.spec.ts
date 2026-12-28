import { expect, test } from '@playwright/test';

test('terms page renders', async ({ page }) => {
  const response = await page.goto('/tos');
  expect(response?.status()).toBe(200);
  await expect(page.getByRole('heading', { level: 1, name: 'Terms of Service' })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'What palpal Is' })).toBeVisible();
});

test('home page renders the search UI', async ({ page }) => {
  const response = await page.goto('/');
  expect(response?.status()).toBe(200);

  const input = page.getByRole('searchbox', { name: 'Search transcripts' });
  await expect(input).toBeVisible();
  await expect(input).toHaveAttribute('placeholder', /search/i);
  await expect(page.getByRole('button', { name: 'Search', exact: true })).toBeVisible();
});

test('home page stays usable when podcasts API fails', async ({ page }) => {
  await page.route('**/api/podcasts', (route) =>
    route.fulfill({
      status: 500,
      contentType: 'application/json',
      body: JSON.stringify({ error: 'upstream unavailable' }),
    }),
  );
  const response = await page.goto('/');
  expect(response?.status()).toBe(200);
  await expect(page.getByRole('searchbox', { name: 'Search transcripts' })).toBeVisible();
});

test('admin login page renders the login form', async ({ page }) => {
  const response = await page.goto('/admin/login');
  expect(response?.status()).toBe(200);

  await expect(page.getByRole('heading', { name: 'palpal admin console' })).toBeVisible();
  const password = page.getByLabel('Password');
  await expect(password).toBeVisible();
  await expect(password).toHaveAttribute('type', 'password');
  await expect(page.getByRole('button', { name: 'Sign in' })).toBeVisible();

  // Filling the field exercises client hydration without contacting conductor.
  await password.fill('not-the-password');
  await expect(password).toHaveValue('not-the-password');
});
