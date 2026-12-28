'use client';

import React, { useEffect, useState } from 'react';
import { ArrowDown, ArrowUp, Plus, Save, X } from 'lucide-react';
import { useAdmin } from './AdminContext';
import { api } from './api';
import { Button } from './ui';

export default function ContentView({
  placeholders,
  loading,
}: {
  placeholders: string[] | null;
  loading: boolean;
}) {
  const admin = useAdmin();
  const [phItems, setPhItems] = useState<string[]>([]);
  const [phDirty, setPhDirty] = useState(false);

  useEffect(() => {
    if (!phDirty) setPhItems(placeholders ?? []);
  }, [placeholders, phDirty]);

  async function savePlaceholders() {
    await admin.run('placeholders-save', async () => {
      const cleaned = phItems.map((s) => s.trim()).filter(Boolean);
      await api('/admin/search-placeholders', {
        method: 'PUT',
        body: JSON.stringify(cleaned),
      });
      setPhDirty(false);
      admin.toast('Search placeholders saved');
      admin.refreshAll();
    });
  }

  function movePlaceholder(index: number, delta: number) {
    const target = index + delta;
    if (target < 0 || target >= phItems.length) return;
    const next = [...phItems];
    [next[index], next[target]] = [next[target], next[index]];
    setPhItems(next);
    setPhDirty(true);
  }

  return (
    <div className="ac-grid" style={{ alignItems: 'start', maxWidth: 720 }}>
      <section className="ac-card">
        <div className="ac-card-header">
          <h2>Search placeholders</h2>
          <div className="ac-card-actions">
            {phDirty ? <span className="ac-tiny ac-warning-text">unsaved</span> : null}
            <Button
              size="sm"
              variant="primary"
              icon={<Save size={12} />}
              loading={admin.isPending('placeholders-save')}
              disabled={!phDirty}
              onClick={savePlaceholders}
            >
              Save
            </Button>
          </div>
        </div>

        <div className="ac-callout" style={{ marginBottom: 10 }}>
          Rotating placeholder text shown in the public search bar. Empty rows are dropped on save.
        </div>

        <div className="ac-list">
          {loading && placeholders === null ? (
            <div className="ac-subtle ac-small" style={{ padding: '8px 0' }}>
              Loading… 
            </div>
          ) : phItems.length === 0 ? (
            <div className="ac-subtle ac-small" style={{ padding: '8px 0' }}>
              No placeholders. Add one below.
            </div>
          ) : (
            phItems.map((item, index) => (
              <div className="ac-row" key={index} style={{ padding: '3px 0' }}>
                <input
                  className="ac-input"
                  style={{ flex: 1 }}
                  value={item}
                  onChange={(e) => {
                    const next = [...phItems];
                    next[index] = e.target.value;
                    setPhItems(next);
                    setPhDirty(true);
                  }}
                />
                <button
                  className="ac-icon-btn"
                  title="Move up"
                  disabled={index === 0}
                  onClick={() => movePlaceholder(index, -1)}
                >
                  <ArrowUp size={12} />
                </button>
                <button
                  className="ac-icon-btn"
                  title="Move down"
                  disabled={index === phItems.length - 1}
                  onClick={() => movePlaceholder(index, 1)}
                >
                  <ArrowDown size={12} />
                </button>
                <button
                  className="ac-icon-btn is-danger"
                  title="Remove"
                  onClick={() => {
                    setPhItems(phItems.filter((_, i) => i !== index));
                    setPhDirty(true);
                  }}
                >
                  <X size={13} />
                </button>
              </div>
            ))
          )}
        </div>

        <Button
          variant="secondary"
          size="sm"
          icon={<Plus size={12} />}
          style={{ marginTop: 10 }}
          onClick={() => {
            setPhItems([...phItems, '']);
            setPhDirty(true);
          }}
        >
          Add placeholder
        </Button>
      </section>
    </div>
  );
}
