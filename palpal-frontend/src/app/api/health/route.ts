import { NextRequest, NextResponse } from 'next/server';
import { checkHealth } from '@/lib/conductor';
import { checkRateLimit, getClientIp } from '@/lib/validation';

const NO_STORE = { 'Cache-Control': 'no-store' };

export async function GET(request: NextRequest) {
  const ip = getClientIp(request);
  // Generous per-IP cap: container/local healthchecks poll from one address so
  // 120/min keeps probes working while bounding abusive loops.
  if (!checkRateLimit(`health:${ip}`, 120, 60_000)) {
    return NextResponse.json(
      { status: 'rate_limited' },
      { status: 429, headers: { ...NO_STORE, 'Retry-After': '60' } },
    );
  }

  try {
    const health = await checkHealth();
    const isHealthy = health.status === 'ok';
    return NextResponse.json(
      { status: isHealthy ? 'healthy' : 'unhealthy' },
      { status: isHealthy ? 200 : 503, headers: NO_STORE },
    );
  } catch {
    return NextResponse.json(
      { status: 'unhealthy' },
      { status: 503, headers: NO_STORE },
    );
  }
}
