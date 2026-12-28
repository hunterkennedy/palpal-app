import { NextRequest, NextResponse } from 'next/server';
import { cookies } from 'next/headers';

export async function POST(request: NextRequest) {
  const fetchSite = request.headers.get('sec-fetch-site');
  if (fetchSite && fetchSite !== 'same-origin') {
    return NextResponse.json({ error: 'Cross-site request rejected' }, { status: 403 });
  }
  const origin = request.headers.get('origin');
  if (origin) {
    try {
      if (new URL(origin).host !== request.headers.get('host')) {
        return NextResponse.json({ error: 'Cross-site request rejected' }, { status: 403 });
      }
    } catch {
      return NextResponse.json({ error: 'Cross-site request rejected' }, { status: 403 });
    }
  }

  (await cookies()).delete('palpal_admin_session');
  return NextResponse.redirect(new URL('/admin/login', request.url), 303);
}
