// @vitest-environment jsdom
import React from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import SearchBar from './SearchBar';
import type { PodcastConfig } from '@/types/podcast';

vi.mock('next/image', () => ({
  default: ({ alt, src }: { alt: string; src: string }) => (
    // eslint-disable-next-line @next/next/no-img-element
    <img alt={alt} src={src} />
  ),
}));

vi.mock('next/dynamic', () => ({
  default: () => function DynamicStub() {
    return null;
  },
}));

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
    image: 'https://example.com/other.jpg',
    socialSections: [],
    enabled: true,
    order: 1,
  },
];

function makeProps(overrides: Partial<React.ComponentProps<typeof SearchBar>> = {}) {
  return {
    searchQuery: '',
    onSearchChange: vi.fn(),
    onSearchClear: vi.fn(),
    onSearch: vi.fn(),
    podcasts,
    selectedPodcasts: [],
    onPodcastSelectionChange: vi.fn(),
    dateRange: 'all' as const,
    onDateRangeChange: vi.fn(),
    groupBy: 'none' as const,
    onGroupByChange: vi.fn(),
    ...overrides,
  };
}

beforeEach(() => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue({ ok: true, json: async () => ({}) }),
  );
});

describe('SearchBar', () => {
  it('renders the search input and submits the current query', async () => {
    const user = userEvent.setup();
    const props = makeProps({ searchQuery: 'history of pods' });
    render(<SearchBar {...props} />);

    const input = screen.getByRole('searchbox', { name: 'Search transcripts' });
    expect(input).toHaveValue('history of pods');
    expect(screen.getByPlaceholderText('Search for your favorite podcast...')).toBe(input);

    await user.click(screen.getByRole('button', { name: 'Search' }));
    expect(props.onSearch).toHaveBeenCalledWith('history of pods');
  });

  it('propagates typing, clearing, and custom placeholders', async () => {
    const user = userEvent.setup();
    const onSearchChange = vi.fn();
    const onSearchClear = vi.fn();
    render(
      <SearchBar
        {...makeProps({
          placeholder: 'Find a moment',
          searchQuery: '',
          onSearchChange,
          onSearchClear,
        })}
      />,
    );

    const input = screen.getByPlaceholderText('Find a moment');
    await user.type(input, 'hi');
    expect(onSearchChange).toHaveBeenCalledWith('h');
    expect(onSearchChange).toHaveBeenCalledWith('i');

    // Without a query there is no clear button.
    expect(screen.queryByRole('button', { name: 'Clear search' })).not.toBeInTheDocument();
  });

  it('clears the search via onSearchClear when a query is present', async () => {
    const user = userEvent.setup();
    const props = makeProps({ searchQuery: 'cats' });
    render(<SearchBar {...props} />);

    await user.click(screen.getByRole('button', { name: 'Clear search' }));
    expect(props.onSearchClear).toHaveBeenCalledTimes(1);
    expect(props.onSearchChange).not.toHaveBeenCalled();
  });

  it('falls back to onSearchChange("") when no clear handler is provided', async () => {
    const user = userEvent.setup();
    const props = makeProps({ searchQuery: 'cats', onSearchClear: undefined });
    render(<SearchBar {...props} />);

    await user.click(screen.getByRole('button', { name: 'Clear search' }));
    expect(props.onSearchChange).toHaveBeenCalledWith('');
  });

  it('selects a podcast from the scope dropdown and closes on Escape', async () => {
    const user = userEvent.setup();
    const props = makeProps();
    render(<SearchBar {...props} />);

    const chip = screen.getByRole('button', { name: /All shows/ });
    await user.click(chip);
    expect(screen.getByText('Search across everything')).toBeInTheDocument();

    await user.click(screen.getByRole('option', { name: /Other Show/ }));
    expect(props.onPodcastSelectionChange).toHaveBeenCalledWith(['other']);

    await user.keyboard('{Escape}');
    expect(screen.queryByText('Search across everything')).not.toBeInTheDocument();
  });

  it('shows the selected show label and active-filter state', () => {
    render(
      <SearchBar
        {...makeProps({
          selectedPodcasts: ['pal'],
          dateRange: 'last_week',
        })}
      />,
    );

    expect(screen.getByRole('button', { name: /PAL Podcast/ })).toBeInTheDocument();
    const filterButton = screen.getByRole('button', { name: 'Open filters' });
    expect(filterButton).toHaveTextContent('Filters active');
  });
});
