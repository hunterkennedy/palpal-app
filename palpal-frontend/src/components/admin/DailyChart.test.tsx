// @vitest-environment jsdom
import React from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import DailyChart from './DailyChart';
import { Modal } from './ui';
import type { AnalyticsDailyPoint } from './types';

function makePoint(overrides: Partial<AnalyticsDailyPoint> = {}): AnalyticsDailyPoint {
  return {
    day: '2026-12-01',
    searches: 10,
    unique_searchers: 5,
    zero_result_searches: 2,
    corrected_searches: 1,
    opens: 4,
    ...overrides,
  };
}

describe('DailyChart', () => {
  it('renders an empty state when there is no daily data', () => {
    render(<DailyChart daily={[]} />);
    expect(screen.getByText('No daily data yet')).toBeInTheDocument();
  });

  it('renders proportional search and open bars with accessible summary', () => {
    const daily = [
      makePoint({ day: '2026-12-01', searches: 10, opens: 4 }),
      makePoint({ day: '2026-12-02', searches: 20, opens: 10 }),
      makePoint({ day: '2026-12-03', searches: 5, opens: 20 }),
    ];
    const { container } = render(<DailyChart daily={daily} />);

    expect(
      screen.getByRole('img', { name: 'Daily searches and result opens' }),
    ).toBeInTheDocument();

    const days = container.querySelectorAll('.ac-chart-day');
    expect(days).toHaveLength(3);
    expect(days[0]).toHaveAttribute(
      'title',
      '2026-12-01: 10 searches, 5 unique searchers, 4 opens',
    );

    const bars = days[1].querySelectorAll<HTMLElement>('.ac-chart-bar');
    expect(bars[0].style.height).toBe('100%');
    expect(bars[1].style.height).toBe('50%');
    // First and last labels are always rendered.
    expect(screen.getByText('12-01')).toBeInTheDocument();
    expect(screen.getByText('12-03')).toBeInTheDocument();
  });
});

describe('admin Modal', () => {
  it('renders an accessible dialog and closes on Escape and close button', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    const { rerender } = render(
      <Modal open title="Edit podcast" subtitle="Details" onClose={onClose}>
        <p>Modal body</p>
      </Modal>,
    );

    const dialog = screen.getByRole('dialog', { name: 'Edit podcast' });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(screen.getByText('Modal body')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Close' })).toHaveFocus();

    await user.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole('button', { name: 'Close' }));
    expect(onClose).toHaveBeenCalledTimes(2);

    rerender(
      <Modal open={false} title="Edit podcast" onClose={onClose}>
        <p>Modal body</p>
      </Modal>,
    );
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
});
