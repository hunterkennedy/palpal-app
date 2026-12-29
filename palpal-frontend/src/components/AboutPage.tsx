'use client';

import { useState } from 'react';
import Image from 'next/image';
import { ChevronDown, Megaphone } from 'lucide-react';
import sanitizeHtml from 'sanitize-html';
import PageViewTracker from '@/components/PageViewTracker';
import { GithubIcon } from '@/components/GithubIcon';
import type { WhatsNewEntry } from '@/lib/conductor';

const CONTACT_EMAIL = process.env.NEXT_PUBLIC_CONTACT_EMAIL ?? 'contact@palpal.app';

function formatDate(iso: string): string {
  return new Date(iso).toLocaleDateString('en-US', {
    year: 'numeric',
    month: 'long',
    day: 'numeric',
  });
}

export default function AboutPage({ entries }: { entries: WhatsNewEntry[] }) {
  const [whatsNewOpen, setWhatsNewOpen] = useState(false);

  return (
    <div>
      <PageViewTracker action="about" />
      {/* Page Header */}
      <div className="mb-12">
        <h1 className="heading-primary">
          About palpal
        </h1>
      </div>

      {/* Main Content */}
      <div className="section-container">
        {/* What's New */}
        <section>
          <div
            className={`card-primary ${whatsNewOpen ? '' : 'cursor-pointer'}`}
            onClick={() => {
              if (!whatsNewOpen) setWhatsNewOpen(true);
            }}
          >
            <button
              type="button"
              onClick={() => setWhatsNewOpen(open => !open)}
              aria-expanded={whatsNewOpen}
              aria-controls="whats-new-content"
              className="w-full flex items-center justify-between text-left cursor-pointer"
            >
              <h2 className="heading-secondary mb-0 flex items-center gap-2">
                <Megaphone
                  className="w-5 h-5"
                  style={{ color: 'var(--accent-primary)' }}
                  aria-hidden="true"
                />
                What&apos;s New
              </h2>
              <ChevronDown
                className={`w-5 h-5 transition-transform duration-200 ${whatsNewOpen ? 'rotate-180' : ''}`}
                style={{ color: 'var(--text-muted)' }}
                aria-hidden="true"
              />
            </button>
            {whatsNewOpen && (
              <div id="whats-new-content" className="text-body space-y-4 mt-4">
                {entries.length === 0 ? (
                  <p>Nothing to show yet.</p>
                ) : (
                  entries.map(entry => (
                    <article key={entry.id}>
                      <div className="text-meta mb-1">{formatDate(entry.posted_at)}</div>
                      <div
                        className="text-body"
                        dangerouslySetInnerHTML={{ __html: sanitizeHtml(entry.content) }}
                      />
                    </article>
                  ))
                )}
              </div>
            )}
          </div>
        </section>

        {/* Story Section */}
        <section>
          <div className="card-primary">
            <h2 className="heading-secondary">About palpal</h2>
            <div className="text-body space-y-4">
              <p>
                palpal started as a search engine for Podcast About List — hence PAL-pal. I really wanted to find a bit where Pierce was talking about roasting marshmallows, and his frustration with people who burn them on purpose. Something about s'mores, marshmallows, dexterity. The site went from a simple one-off script that made Youtube transcriptions to a much more sophisticated setup with a management server, disparate workers running on GPUs, and essentially two full rewrites of the backend. The site is now mostly automatic.
              </p>
              <p>
                I love PAL and Joe Box and hope that I can help fellow fans with finding their favorite bits. I am a software engineer for my real life job, and this a passion project. I do not and will not host ads. I feel very lucky to be able to make crap like this. I have learned an incredible amount about hosting, server and site management, and modern technologies and challenges.
              </p>
            </div>
          </div>
        </section>

        {/* Search Tips */}
        <section>
          <div className="card-primary">
            <h2 className="heading-secondary">Search Tips</h2>
            <div className="text-body space-y-4">
              <p>
                palpal uses full-text search to find what you're looking for. Here are some tips to get better results:
              </p>

              <div>
                  <h3 className="heading-tertiary">✍️ By Default, All Words Are Searched</h3>
                  <p className="text-meta">
                    If you search for multiple words without quotes, results must contain <strong>all</strong> of those words, but not necessarily together.
                    <br />
                    A search for <code>even a peppermint</code> will match content that includes both "even" and "peppermint" anywhere in the text.
                  </p>
                </div>

              <div className="space-y-4 ml-2">
                <div>
                  <h3 className="heading-tertiary">🔍 Use Quotes for Exact Phrases</h3>
                  <p className="text-meta">
                    To find an exact sequence of words, wrap them in double quotes.
                    <br />
                    For example, <code>"there's multiple"</code> will only find results where those two words appear together in that order.
                  </p>
                </div>

                <div>
                  <h3 className="heading-tertiary">➖ Exclude Words with a Minus Sign</h3>
                  <p className="text-meta">
                    You can exclude results that contain a specific word by putting a hyphen (<code>-</code>) directly in front of it.
                    <br />
                    For example, <code>eating -poop</code> will find content about eating that does not mention poop.
                  </p>
                </div>

                <div>
                  <h3 className="heading-tertiary">↔️ Use OR for Either/Or Searches</h3>
                  <p className="text-meta">
                    Use the uppercase word <code>OR</code> between terms to match results containing either one.
                    <br />
                    For example, <code>marshmallows OR smores</code> will find content that mentions either word.
                  </p>
                </div>

              </div>
            </div>
          </div>
        </section>


        {/* Technical Overview */}
        <section>
          <div className="card-primary">
            <h2 className="heading-secondary">Technical Overview</h2>
            <div className="text-body space-y-4">
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                <a href="https://nextjs.org/" target="_blank" rel="noopener noreferrer" className="card-secondary cursor-pointer">
                  <h3 className="heading-tertiary mb-2">🚀 <span className="text-orange-400">Next.js</span></h3>
                  <p className="text-meta">React framework for the frontend and API</p>
                </a>
                <a href="https://www.postgresql.org/" target="_blank" rel="noopener noreferrer" className="card-secondary cursor-pointer">
                  <h3 className="heading-tertiary mb-2">🔍 <span className="text-orange-400">PostgreSQL</span></h3>
                  <p className="text-meta">Full-text search via tsvector/tsquery</p>
                </a>
                <a href="https://github.com/m-bain/whisperX" target="_blank" rel="noopener noreferrer" className="card-secondary cursor-pointer">
                  <h3 className="heading-tertiary mb-2">🎤 <span className="text-orange-400">WhisperX</span></h3>
                  <p className="text-meta">GPU accelerated AI transcription (via blurb)</p>
                </a>
                <a href="https://github.com/yt-dlp/yt-dlp" target="_blank" rel="noopener noreferrer" className="card-secondary cursor-pointer">
                  <h3 className="heading-tertiary mb-2">📺 <span className="text-orange-400">yt-dlp</span></h3>
                  <p className="text-meta">Youtube downloader/archive management</p>
                </a>
                <a href="https://www.docker.com/" target="_blank" rel="noopener noreferrer" className="card-secondary cursor-pointer">
                  <h3 className="heading-tertiary mb-2">🐳 <span className="text-orange-400">Docker</span></h3>
                  <p className="text-meta">I hardly know her!</p>
                </a>
              </div>
            </div>
          </div>
        </section>

        {/* Source Code */}
        <section>
          <div className="card-primary">
            <h2 className="heading-secondary">Source Code</h2>
            <p className="text-body mb-4">palpal is open source. Check out the code on GitHub:</p>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <a
                href="https://github.com/hunterkennedy/palpal-app"
                target="_blank"
                rel="noopener noreferrer"
                className="card-secondary cursor-pointer"
              >
                <h3 className="heading-tertiary mb-2 flex items-center gap-2">
                  <GithubIcon size={16} className="text-orange-400" />
                  <span className="text-orange-400">palpal-app</span>
                </h3>
                <p className="text-meta">Frontend, conductor pipeline, and infrastructure</p>
              </a>
              <a
                href="https://github.com/hunterkennedy/blurb"
                target="_blank"
                rel="noopener noreferrer"
                className="card-secondary cursor-pointer"
              >
                <h3 className="heading-tertiary mb-2 flex items-center gap-2">
                  <GithubIcon size={16} className="text-orange-400" />
                  <span className="text-orange-400">blurb</span>
                </h3>
                <p className="text-meta">GPU-accelerated transcription service</p>
              </a>
            </div>
          </div>
        </section>

        {/* Ko-fi Support */}
        <section>
          <div className="card-primary">
            <h2 className="heading-secondary">Support palpal</h2>
            <p className="text-body mb-6">If you find palpal useful, consider buying me a coffee!</p>
            <div className="flex justify-center">
              <a href="https://ko-fi.com/hunterkennedysoftware" target="_blank" rel="noopener noreferrer">
                <Image src="/support_me_on_kofi_badge_red.png" alt="Support me on Ko-fi" width={223} height={60} />
              </a>
            </div>
          </div>
        </section>

        {/* Contact Section */}
        <section>
          <div className="card-elevated" style={{ background: 'linear-gradient(to right, rgba(251, 146, 60, 0.1), rgba(249, 115, 22, 0.1))', borderColor: 'var(--border-accent)' }}>
            <div className="text-center">
              <h2 className="heading-secondary">Get In Touch</h2>
              <p className="text-body mb-6">
                If you have suggestions, see an issue, or have a feature idea, please contact me!
              </p>
              <a
                href={`mailto:${CONTACT_EMAIL}`}
                target="_blank"
                rel="noopener noreferrer"
                className="btn-primary"
              >
                Contact Me
              </a>
            </div>
          </div>
        </section>
      </div>
    </div>
  );
}
