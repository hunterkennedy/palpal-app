// @vitest-environment jsdom
import React, { useState } from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import FilterModal from './FilterModal';
import type { PodcastConfig } from '@/types/podcast';

const podcasts: PodcastConfig[] = [
  {
    id: 'pal',
    displayName: 'PAL Podcast',
    image: '',
    socialSections: [],
    enabled: true,
    order: 0,
  },
  {
    id: 'other',
    displayName: 'Other Show',
    image: '',
    socialSections: [],
    enabled: true,
    order: 1,
  },
  {
    id: 'disabled',
    displayName: 'Disabled Show',
    image: '',
    socialSections: [],
    enabled: false,
    order: 2,
  },
];

function renderModal(overrides: Partial<React.ComponentProps<typeof FilterModal>> = {}) {
  const props: React.ComponentProps<typeof FilterModal> = {
    isOpen: true,
    onClose: vi.fn(),
    podcasts,
    selectedPodcasts: ['pal'],
    dateRange: 'all',
    groupBy: 'none',
    onApplyFilters: vi.fn(),
    ...overrides,
  };
  const result = render(<FilterModal {...props} />);
  return { ...result, props };
}

function FilterModalHarness() {
  const [open, setOpen] = useState(false);
  return (
    <div>
      <button type="button" onClick={() => setOpen(true)}>
        Open filters
      </button>
      <FilterModal
        isOpen={open}
        onClose={() => setOpen(false)}
        podcasts={podcasts}
        selectedPodcasts={['pal']}
        dateRange="all"
        groupBy="none"
        onApplyFilters={vi.fn()}
      />
    </div>
  );
}

describe('FilterModal accessibility', () => {
  it('traps focus, closes on Escape, locks scroll and restores focus', async () => {
    const user = userEvent.setup();
    render(<FilterModalHarness />);

    const trigger = screen.getByRole('button', { name: 'Open filters' });
    trigger.focus();
    await user.click(trigger);

    const dialog = screen.getByRole('dialog');
    expect(dialog).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Close filters' })).toHaveFocus();
    expect(document.body.style.overflow).toBe('hidden');

    // Shift+Tab from the first focusable wraps to the last (Apply Filters).
    await user.tab({ shift: true });
    expect(screen.getByRole('button', { name: 'Apply Filters' })).toHaveFocus();

    // Tab from the last focusable wraps back to the first.
    await user.tab();
    expect(screen.getByRole('button', { name: 'Close filters' })).toHaveFocus();

    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(trigger).toHaveFocus();
    expect(document.body.style.overflow).toBe('');
  });

  it('closes when the backdrop is clicked', async () => {
    const user = userEvent.setup();
    const { props } = renderModal();
    const dialog = screen.getByRole('dialog');
    // Backdrop is the dialog's previous sibling inside the portal wrapper.
    const backdrop = dialog.previousElementSibling as HTMLElement;
    await user.click(backdrop);
    expect(props.onClose).toHaveBeenCalledTimes(1);
  });
});

describe('FilterModal behavior', () => {
  it('applies edited podcast, date and grouping selections', async () => {
    const user = userEvent.setup();
    const { props } = renderModal({ dateRange: 'last_week' });

    // Disabled podcasts are not offered.
    expect(screen.queryByText('Disabled Show')).not.toBeInTheDocument();
    const palCheckbox = screen.getByRole('checkbox', { name: 'PAL Podcast' });
    const otherCheckbox = screen.getByRole('checkbox', { name: 'Other Show' });
    expect(palCheckbox).toBeChecked();
    expect(otherCheckbox).not.toBeChecked();

    await user.click(otherCheckbox);
    await user.click(screen.getByRole('radio', { name: 'Last Month' }));
    await user.click(screen.getByRole('radio', { name: 'Podcast' }));
    await user.click(screen.getByRole('button', { name: 'Apply Filters' }));

    expect(props.onApplyFilters).toHaveBeenCalledWith({
      selectedPodcasts: ['pal', 'other'],
      dateRange: 'last_month',
      groupBy: 'podcast',
      customStartDate: '',
      customEndDate: '',
    });
    expect(props.onClose).toHaveBeenCalled();
  });

  it('resets local edits back to enabled podcasts and defaults', async () => {
    const user = userEvent.setup();
    const { props } = renderModal({
      selectedPodcasts: ['pal'],
      dateRange: 'last_week',
      groupBy: 'episode',
    });

    await user.click(screen.getByRole('button', { name: 'Reset' }));
    await user.click(screen.getByRole('button', { name: 'Apply Filters' }));

    expect(props.onApplyFilters).toHaveBeenCalledWith({
      selectedPodcasts: ['pal', 'other'],
      dateRange: 'all',
      groupBy: 'none',
      customStartDate: '',
      customEndDate: '',
    });
  });

  it('shows and submits custom date range inputs', async () => {
    const user = userEvent.setup();
    const { props } = renderModal();

    await user.click(screen.getByRole('radio', { name: 'Custom Range' }));
    const [start, end] = document.querySelectorAll<HTMLInputElement>('input[type="date"]');
    expect(start).toBeInTheDocument();
    expect(end).toBeInTheDocument();
    fireEvent.change(start, { target: { value: '2026-01-01' } });
    fireEvent.change(end, { target: { value: '2026-01-31' } });
    await user.click(screen.getByRole('button', { name: 'Apply Filters' }));

    expect(props.onApplyFilters).toHaveBeenCalledWith(
      expect.objectContaining({
        dateRange: 'custom',
        customStartDate: '2026-01-01',
        customEndDate: '2026-01-31',
      }),
    );
  });

  it('rejects an incomplete or reversed custom date range', async () => {
    const user = userEvent.setup();
    const { props } = renderModal();

    await user.click(screen.getByRole('radio', { name: 'Custom Range' }));
    const [start, end] = document.querySelectorAll<HTMLInputElement>('input[type="date"]');
    fireEvent.change(start, { target: { value: '2026-02-10' } });
    fireEvent.change(end, { target: { value: '2026-02-01' } });
    await user.click(screen.getByRole('button', { name: 'Apply Filters' }));

    expect(screen.getByRole('alert')).toHaveTextContent('Start date must be on or before end date.');
    expect(props.onApplyFilters).not.toHaveBeenCalled();
    expect(props.onClose).not.toHaveBeenCalled();
  });

  it('labels the custom date inputs', async () => {
    const user = userEvent.setup();
    renderModal();

    await user.click(screen.getByRole('radio', { name: 'Custom Range' }));
    expect(screen.getByLabelText('Start Date')).toBeInTheDocument();
    expect(screen.getByLabelText('End Date')).toBeInTheDocument();
  });

  it('renders nothing while closed', () => {
    renderModal({ isOpen: false });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
});
