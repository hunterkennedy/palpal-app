'use server';

import { cookies, headers } from 'next/headers';
import { redirect } from 'next/navigation';
import { ADMIN_SESSION_SECONDS, createAdminToken } from '@/lib/auth';
import { checkAdminRateLimit, resetAdminRateLimit } from '@/lib/adminRateLimit';
import { getClientIpFromHeaders } from '@/lib/validation';
import { safeCompare } from '@/lib/safeCompare';

export async function loginAction(formData: FormData) {
  const requestHeaders = await headers();
  const rateKey = `admin:login:${getClientIpFromHeaders(requestHeaders)}`;
  const attempt = checkAdminRateLimit(rateKey, 8, 15 * 60_000);
  if (!attempt.ok) {
    redirect('/admin/login?error=rate');
  }

  const password = formData.get('password') as string;
  const expected = process.env.ADMIN_PASSWORD;
  if (!password || !expected || !safeCompare(password, expected)) {
    redirect('/admin/login?error=1');
  }
  resetAdminRateLimit(rateKey);

  const token = await createAdminToken();
  (await cookies()).set('palpal_admin_session', token, {
    httpOnly: true,
    secure: process.env.NODE_ENV === 'production',
    sameSite: 'strict',
    maxAge: ADMIN_SESSION_SECONDS,
    path: '/',
  });
  redirect('/admin');
}
