import { NextRequest, NextResponse } from 'next/server';
import { getPodcasts } from '@/lib/conductor';
import { buildCorsHeaders } from '@/lib/cors';

export async function GET(request: NextRequest) {
  try {
    const raw = await getPodcasts();

    const podcasts = raw.map(p => ({
      id: p.id,
      displayName: p.display_name,
      image: p.has_icon ? `/api/podcast-image/${p.id}` : '',
      socialSections: (p.social_sections || []).map(section => ({
        title: section.title,
        titleColor: section.titleColor,
        links: section.links.map(link => ({
          site: link.site,
          title: link.title,
          link: link.link,
          icon: null,
          hoverColor: link.hoverColor,
        })),
      })),
      enabled: true,
      order: p.display_order,
    }));

    return NextResponse.json(podcasts, {
      headers: {
        'Cache-Control': 'public, s-maxage=300, stale-while-revalidate=3600',
        'Content-Type': 'application/json',
        ...buildCorsHeaders(request.headers.get('origin'), 'GET, OPTIONS', 'Content-Type, X-Requested-With'),
      },
    });
  } catch (error) {
    console.error('Podcasts API error:', error);
    return NextResponse.json({ error: 'Failed to load podcast configurations' }, { status: 500 });
  }
}

export async function OPTIONS(request: NextRequest) {
  const origin = request.headers.get('origin');
  const headers = buildCorsHeaders(origin, 'GET, OPTIONS', 'Content-Type, X-Requested-With');
  return new NextResponse(null, { status: origin ? 200 : 204, headers });
}
