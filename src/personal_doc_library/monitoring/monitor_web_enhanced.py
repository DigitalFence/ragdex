#!/usr/bin/env python3
"""
Enhanced web monitoring interface for Personal Document Library indexing
Shows detailed status, progress, and book listings
"""

from flask import Flask, render_template_string, jsonify, request
import json
import os
from datetime import datetime
from personal_doc_library.core.config import config
import math

app = Flask(__name__)

# Paths from config - use absolute paths to avoid working directory issues
DB_DIR = str(config.db_directory)
BOOKS_DIR = str(config.books_directory)
STATUS_FILE = os.path.join(DB_DIR, "index_status.json")
INDEX_FILE = os.path.join(DB_DIR, "book_index.json")  
FAILED_PDFS_FILE = os.path.join(DB_DIR, "failed_pdfs.json")
LOCK_FILE = "/tmp/spiritual_library_index.lock"

SUPPORTED_EXTENSIONS = ('.pdf', '.docx', '.doc', '.epub', '.mobi', '.azw', '.azw3',
                        '.pptx', '.ppt', '.emlx', '.eml', '.olm')

# A PDF of at least this size with more than this many megabytes per passage is
# flagged as "low text".
THIN_MIN_FILE_MB = 1
THIN_MB_PER_PASSAGE = 0.5

# Plain-language groups for the failed list: (substring of the error, label, what to do)
FAILURE_REASONS = (
    ('skipped by user', 'Skipped', 'You chose to skip these. Retry puts them back in the queue.'),
    ('no content extracted', 'No text found',
     'Usually a scanned document, where every page is a picture. OCR may recover the text.'),
    ('not a zip archive', 'Word file not readable',
     'The Word reader rejected these. For an old .doc file, saving it as .docx usually fixes it.'),
    ('not a word file', 'Word file not readable',
     'The Word reader rejected these. For an old .doc file, saving it as .docx usually fixes it.'),
    ('encrypt', 'Password protected', 'Remove the password from the file, then retry.'),
    ('decrypt', 'Password protected', 'Remove the password from the file, then retry.'),
    ('password', 'Password protected', 'Remove the password from the file, then retry.'),
    ('timeout', 'Took too long', 'Processing ran out of time. Retry, or split the file into smaller parts.'),
    ('timed out', 'Took too long', 'Processing ran out of time. Retry, or split the file into smaller parts.'),
    ('page tree', 'Damaged file', 'The file structure is broken. Re-saving or re-exporting it may help.'),
    ('empty', 'Empty file', 'The file has no content to index.'),
)


def classify_failure(error):
    """Return (label, help) describing a failed document's error in plain words."""
    text = str(error or '').lower()
    for needle, label, help_text in FAILURE_REASONS:
        if needle in text:
            return label, help_text
    return 'Other error', ''


def shorten_error(error, full_path):
    """Drop the document's own path from an error; the row already shows it."""
    if not full_path or full_path not in error:
        return error
    before, after = error.split(full_path, 1)
    before = before.rstrip(' :"\'(')
    after = after.lstrip('"\')')
    if before.lower() in ('file', ''):
        return after.strip(' ,:') or error
    return (before + after).strip() or error


def is_thin(path, info):
    """True for a PDF that yielded far less text than its size implies (likely a scan).

    The index only records pages that had text, so page count cannot show this;
    megabytes of file per passage can.
    """
    if not path.lower().endswith('.pdf'):
        return False
    try:
        size_mb = os.path.getsize(os.path.join(BOOKS_DIR, path)) / 1_000_000
    except OSError:
        return False
    chunks = max(info.get('chunks', 0) or 0, 1)
    return size_mb >= THIN_MIN_FILE_MB and size_mb / chunks > THIN_MB_PER_PASSAGE


def load_json(path):
    """Read a JSON state file, returning {} if it is missing or unreadable."""
    try:
        with open(path, 'r') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}

# HTML template
HTML_TEMPLATE = """
<!DOCTYPE html>
<html lang="en">
<head>
    <title>Ragdex Library</title>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
        :root {
            color-scheme: light dark;
            --bg: #f6f6f4;
            --surface: #ffffff;
            --line: #e4e4df;
            --line-soft: #efefeb;
            --text: #1f2328;
            --muted: #6a6f76;
            --accent: #2f5fd0;
            --accent-soft: #e9effc;
            --ok: #1a7f4b;
            --ok-soft: #e3f4ea;
            --warn: #9a5b00;
            --warn-soft: #fbf0d9;
            --bad: #b3261e;
            --bad-soft: #fbe9e7;
            --radius: 10px;
        }
        @media (prefers-color-scheme: dark) {
            :root {
                --bg: #15171a;
                --surface: #1d2024;
                --line: #2e3238;
                --line-soft: #262a2f;
                --text: #e6e8eb;
                --muted: #9aa1aa;
                --accent: #7da2f5;
                --accent-soft: #232f4a;
                --ok: #5fcf93;
                --ok-soft: #1b3327;
                --warn: #e6b455;
                --warn-soft: #3a2f17;
                --bad: #f08a80;
                --bad-soft: #3d201d;
            }
        }
        * { box-sizing: border-box; margin: 0; padding: 0; }
        body {
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
            font-size: 14px;
            line-height: 1.5;
            background: var(--bg);
            color: var(--text);
        }
        .page { max-width: 1180px; margin: 0 auto; padding: 28px 24px 60px; }

        /* Header */
        .top { display: flex; align-items: center; gap: 16px; flex-wrap: wrap; margin-bottom: 22px; }
        .top h1 { font-size: 20px; font-weight: 650; letter-spacing: -0.01em; }
        .top .where { color: var(--muted); font-size: 13px; overflow-wrap: anywhere; }
        .top .spacer { flex: 1; }
        .pill {
            display: inline-flex; align-items: center; gap: 8px;
            padding: 5px 12px; border-radius: 999px;
            font-size: 13px; font-weight: 600;
            background: var(--ok-soft); color: var(--ok);
        }
        .pill .dot { width: 8px; height: 8px; border-radius: 50%; background: currentColor; }
        .pill.indexing { background: var(--accent-soft); color: var(--accent); }
        .pill.indexing .dot { animation: pulse 1.2s ease-in-out infinite; }
        .pill.paused { background: var(--warn-soft); color: var(--warn); }
        .pill.error { background: var(--bad-soft); color: var(--bad); }
        @keyframes pulse { 50% { opacity: 0.3; } }
        @media (prefers-reduced-motion: reduce) { .pill.indexing .dot { animation: none; } }
        .updated { color: var(--muted); font-size: 12px; }

        /* Buttons */
        button { font: inherit; color: inherit; cursor: pointer; }
        .btn {
            padding: 6px 12px; border-radius: 7px;
            border: 1px solid var(--line); background: var(--surface);
            font-size: 13px; font-weight: 550;
        }
        .btn:hover { border-color: var(--muted); }
        .btn:disabled { opacity: 0.5; cursor: default; }
        .btn.small { padding: 3px 9px; font-size: 12px; }
        .btn.primary { background: var(--accent); border-color: var(--accent); color: #fff; }
        @media (prefers-color-scheme: dark) { .btn.primary { color: #10131a; } }
        :focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }

        /* Stat tiles */
        .tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; margin-bottom: 16px; }
        .tile {
            background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius);
            padding: 14px 16px; text-align: left;
        }
        button.tile:hover { border-color: var(--muted); }
        .tile .label { color: var(--muted); font-size: 12px; font-weight: 550; }
        .tile .value { font-size: 26px; font-weight: 650; letter-spacing: -0.02em; font-variant-numeric: tabular-nums; margin-top: 2px; }
        .tile .hint { color: var(--muted); font-size: 12px; }
        .tile.warn .value { color: var(--warn); }
        .tile.bad .value { color: var(--bad); }

        /* Panels */
        .panel { background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius); margin-bottom: 16px; }
        .panel-pad { padding: 16px 18px; }
        .notice { padding: 10px 14px; border-radius: 8px; font-size: 13px; margin-bottom: 16px; background: var(--warn-soft); color: var(--warn); }
        .notice.bad { background: var(--bad-soft); color: var(--bad); }
        [hidden] { display: none !important; }

        /* Progress */
        .now-head { display: flex; justify-content: space-between; gap: 12px; align-items: baseline; flex-wrap: wrap; }
        .now-head strong { font-size: 14px; }
        .bar { height: 8px; background: var(--line-soft); border-radius: 999px; overflow: hidden; margin: 10px 0; }
        .bar > div { height: 100%; width: 0; background: var(--accent); border-radius: 999px; transition: width 0.4s ease; }
        .now-file { overflow-wrap: anywhere; font-weight: 550; }
        .facts { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 10px 20px; margin-top: 12px; padding-top: 12px; border-top: 1px solid var(--line-soft); }
        .facts dt { color: var(--muted); font-size: 12px; }
        .facts dd { font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
        .muted { color: var(--muted); }
        .small { font-size: 12px; }

        /* Tabs and toolbar */
        .tabs { display: flex; gap: 4px; padding: 10px 12px 0; border-bottom: 1px solid var(--line); }
        .tab {
            padding: 8px 12px; border: none; background: none;
            font-weight: 600; font-size: 14px; color: var(--muted);
            border-bottom: 2px solid transparent; margin-bottom: -1px;
        }
        .tab[aria-selected="true"] { color: var(--text); border-bottom-color: var(--accent); }
        .tab .count { font-weight: 500; color: var(--muted); margin-left: 4px; font-variant-numeric: tabular-nums; }
        .toolbar { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; padding: 12px 16px; }
        .toolbar input[type="search"] {
            flex: 1; min-width: 220px; padding: 7px 10px;
            border: 1px solid var(--line); border-radius: 7px;
            background: var(--bg); color: var(--text); font: inherit;
        }
        .toolbar label { display: inline-flex; align-items: center; gap: 6px; font-size: 13px; color: var(--muted); }
        .result-count { color: var(--muted); font-size: 13px; font-variant-numeric: tabular-nums; }

        /* Tables */
        .table-wrap { overflow-x: auto; }
        table { width: 100%; border-collapse: collapse; }
        th {
            text-align: left; font-size: 12px; font-weight: 600; color: var(--muted);
            padding: 8px 16px; border-top: 1px solid var(--line); border-bottom: 1px solid var(--line);
            background: var(--bg); white-space: nowrap;
        }
        th button { border: none; background: none; font: inherit; color: inherit; padding: 0; }
        th button:hover { color: var(--text); }
        th .arrow { display: inline-block; width: 10px; }
        td { padding: 9px 16px; border-bottom: 1px solid var(--line-soft); vertical-align: top; }
        tr:last-child td { border-bottom: none; }
        tbody tr:hover { background: var(--bg); }
        .num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
        .nowrap { white-space: nowrap; }
        .doc-name { font-weight: 550; overflow-wrap: anywhere; }
        .doc-folder { color: var(--muted); font-size: 12px; overflow-wrap: anywhere; }
        .tag {
            display: inline-block; padding: 1px 7px; border-radius: 5px;
            font-size: 11px; font-weight: 600; letter-spacing: 0.02em;
            background: var(--line-soft); color: var(--muted);
        }
        .tag.warn { background: var(--warn-soft); color: var(--warn); }
        .actions { white-space: nowrap; text-align: right; }
        .actions .btn + .btn { margin-left: 4px; }
        .empty { padding: 36px 16px; text-align: center; color: var(--muted); }

        .group-head { padding: 12px 16px 6px; font-weight: 650; font-size: 13px; }
        .group-head .count { color: var(--muted); font-weight: 500; margin-left: 4px; }
        .group-help { padding: 0 16px 8px; color: var(--muted); font-size: 12px; }
        .failed-table { table-layout: fixed; }
        .failed-table td.when { width: 190px; }
        .failed-table td.actions { width: 250px; }
        .err { color: var(--muted); font-size: 12px; overflow-wrap: anywhere; }

        .pager { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 10px 16px; border-top: 1px solid var(--line); flex-wrap: wrap; }
        .pager .btns { display: flex; gap: 6px; align-items: center; }

        #toasts { position: fixed; right: 20px; bottom: 20px; display: flex; flex-direction: column; gap: 8px; z-index: 10; max-width: 420px; }
        .toast { background: var(--text); color: var(--bg); padding: 10px 14px; border-radius: 8px; font-size: 13px; box-shadow: 0 6px 20px rgba(0,0,0,0.25); overflow-wrap: anywhere; }
    </style>
</head>
<body>
<div class="page">
    <header class="top">
        <div>
            <h1>Ragdex Library</h1>
            <div class="where" id="library-path"></div>
        </div>
        <div class="spacer"></div>
        <span class="updated" id="status-time"></span>
        <span class="pill" id="status-pill"><span class="dot"></span><span id="status-text">Loading</span></span>
        <button class="btn" id="pause-btn" hidden>Pause indexing</button>
        <button class="btn primary" id="resume-btn" hidden>Resume indexing</button>
    </header>

    <div class="notice bad" id="offline-notice" hidden>The dashboard can't reach its server. The numbers below may be out of date.</div>
    <div class="notice" id="lock-notice" hidden></div>

    <section class="tiles" aria-label="Library totals">
        <div class="tile"><div class="label">Documents indexed</div><div class="value" id="total-books">–</div><div class="hint" id="books-hint">&nbsp;</div></div>
        <div class="tile"><div class="label">Passages</div><div class="value" id="total-chunks">–</div><div class="hint">searchable pieces of text</div></div>
        <div class="tile" id="emails-tile" hidden><div class="label">Emails</div><div class="value" id="total-emails">–</div><div class="hint">&nbsp;</div></div>
        <div class="tile"><div class="label">Waiting</div><div class="value" id="pending">–</div><div class="hint">not indexed yet</div></div>
        <button class="tile" id="thin-tile" title="Show these documents"><div class="label">Low text</div><div class="value" id="thin-books">–</div><div class="hint">indexed, little text found</div></button>
        <button class="tile" id="failed-tile" title="Show these documents"><div class="label">Failed</div><div class="value" id="failed-count">–</div><div class="hint">could not be indexed</div></button>
    </section>

    <section class="panel panel-pad" id="now-panel" hidden>
        <div class="now-head">
            <strong id="now-title">Indexing</strong>
            <span class="muted small" id="now-detail"></span>
        </div>
        <div class="bar"><div id="progress-fill"></div></div>
        <div class="now-file" id="now-file"></div>
        <dl class="facts" id="now-facts"></dl>
    </section>

    <section class="panel">
        <div class="tabs" role="tablist">
            <button class="tab" role="tab" id="tab-indexed" aria-selected="true" data-tab="indexed">Indexed<span class="count" id="tab-indexed-count"></span></button>
            <button class="tab" role="tab" id="tab-failed" aria-selected="false" data-tab="failed">Failed<span class="count" id="tab-failed-count"></span></button>
        </div>

        <div id="indexed-view">
            <div class="toolbar">
                <input type="search" id="search-input" placeholder="Filter by title or folder" aria-label="Filter documents">
                <label><input type="checkbox" id="thin-only"> Low text only</label>
                <span class="result-count" id="result-count"></span>
            </div>
            <div class="table-wrap" id="books-table"><div class="empty">Loading documents…</div></div>
            <div class="pager" id="pager" hidden>
                <span class="result-count" id="pager-range"></span>
                <span class="btns">
                    <button class="btn small" id="prev-page">Previous</button>
                    <span class="result-count" id="pager-page"></span>
                    <button class="btn small" id="next-page">Next</button>
                </span>
            </div>
        </div>

        <div id="failed-view" hidden>
            <div id="failed-list"><div class="empty">Loading…</div></div>
        </div>
    </section>
</div>
<div id="toasts" aria-live="polite"></div>

<script>
    const state = { page: 1, totalPages: 1, search: '', sort: 'name', dir: 'asc', thinOnly: false, tab: 'indexed', indexing: false };
    const $ = id => document.getElementById(id);
    const fmt = n => (n === undefined || n === null) ? '–' : Number(n).toLocaleString();

    function esc(value) {
        return String(value === undefined || value === null ? '' : value)
            .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    }

    function toast(message) {
        const el = document.createElement('div');
        el.className = 'toast';
        el.textContent = message;
        $('toasts').appendChild(el);
        setTimeout(() => el.remove(), 6000);
    }

    function ago(iso) {
        const then = new Date(iso);
        if (isNaN(then)) return '';
        const mins = Math.round((Date.now() - then.getTime()) / 60000);
        if (mins < 1) return 'just now';
        if (mins < 60) return mins + ' min ago';
        const hours = Math.round(mins / 60);
        if (hours < 24) return hours + (hours === 1 ? ' hour ago' : ' hours ago');
        return then.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
    }

    function when(iso) {
        const d = new Date(iso);
        if (isNaN(d)) return '–';
        return d.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' }) + ', ' +
               d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
    }

    function getJSON(url, options) {
        return fetch(url, options).then(r => r.json()).then(data => { $('offline-notice').hidden = true; return data; });
    }

    function splitPath(path) {
        const i = path.lastIndexOf('/');
        return i < 0 ? { name: path, folder: '' } : { name: path.slice(i + 1), folder: path.slice(0, i) };
    }

    function fileType(path) {
        const i = path.lastIndexOf('.');
        return i < 0 ? '' : path.slice(i + 1).toUpperCase();
    }

    /* ---------- Status ---------- */
    const STAGE_LABELS = { loading: 'Reading the file', extracting: 'Extracting text', chunking: 'Splitting into passages', embedding: 'Preparing passages for search' };

    function updateStatus() {
        Promise.all([getJSON('/api/status'), getJSON('/api/pause-status')]).then(([data, pause]) => {
            const details = data.details || {};
            const active = Object.keys(STAGE_LABELS).includes(details.stage);
            let mode = data.status || 'idle';
            if (pause.paused) mode = 'paused';
            else if (mode !== 'indexing' && active) mode = 'indexing';

            const labels = { idle: 'Up to date, watching for changes', indexing: 'Indexing', paused: 'Paused', error: 'Error' };
            $('status-pill').className = 'pill ' + (labels[mode] ? mode : 'idle');
            $('status-text').textContent = labels[mode] || mode;
            $('status-time').textContent = mode === 'idle' && data.timestamp ? 'Last activity ' + ago(data.timestamp) : '';

            const wasIndexing = state.indexing;
            state.indexing = mode === 'indexing';
            $('pause-btn').hidden = mode !== 'indexing';
            $('resume-btn').hidden = mode !== 'paused';

            const showNow = mode === 'indexing' || mode === 'paused';
            $('now-panel').hidden = !showNow;
            if (showNow) renderNow(mode, data);
            if (wasIndexing && !state.indexing) { updateStats(); loadBooks(); }
        }).catch(() => { $('offline-notice').hidden = false; });
    }

    function renderNow(mode, data) {
        const details = data.details || {};
        const facts = [];
        let percent = 0, title = mode === 'paused' ? 'Paused' : 'Indexing', detail = '';

        if (details.progress) {
            const parts = String(details.progress).split('/').map(n => parseInt(n, 10));
            const current = parts[0] || 0, total = parts[1] || 0;
            percent = total > 0 ? current / total * 100 : 0;
            title += ' document ' + fmt(current) + ' of ' + fmt(total);
            detail = fmt(Math.max(total - current, 0)) + ' to go';
            facts.push(['Overall progress', Math.round(percent) + '% (' + fmt(current) + ' of ' + fmt(total) + ')']);
        }
        if (details.success !== undefined || details.failed !== undefined) {
            facts.push(['This run', fmt(details.success || 0) + ' indexed, ' + fmt(details.failed || 0) + ' failed']);
        }
        if (details.stage) facts.push(['Stage', STAGE_LABELS[details.stage] || details.stage]);

        const batch = new RegExp('Batch ([0-9]+)/([0-9]+)').exec(details.current_batch || '');
        if (batch) {
            const done = parseInt(batch[1], 10), all = parseInt(batch[2], 10);
            const batchPercent = all > 0 ? done / all * 100 : 0;
            facts.push(['This document', 'Batch ' + fmt(done) + ' of ' + fmt(all) + ' (' + Math.round(batchPercent) + '%)']);
            if (!details.progress) percent = batchPercent;
        } else if (details.current_batch) {
            facts.push(['This document', String(details.current_batch)]);
        }
        if (details.total_pages) facts.push(['Pages', fmt(details.total_pages)]);
        if (details.chunks_generated !== undefined && details.chunks_generated !== null) {
            facts.push(['Passages so far', fmt(details.chunks_generated)]);
        }
        if (details.last_run) facts.push(['Last run', when(details.last_run)]);
        if (details.indexed !== undefined) facts.push(['Files indexed', fmt(details.indexed)]);
        if (state.lock && state.lock.exists) {
            facts.push(['Index lock', 'Held by PID ' + (state.lock.pid || 'unknown') + ' for ' +
                Math.round(state.lock.age_minutes || 0) + ' min' + (state.lock.stale ? ' (stale)' : '')]);
        } else if (state.lock) {
            facts.push(['Index lock', 'Not held']);
        }
        if (data.timestamp) facts.push(['Status updated', when(data.timestamp)]);

        $('now-title').textContent = title;
        $('now-detail').textContent = detail;
        $('progress-fill').style.width = Math.min(percent, 100) + '%';
        $('now-file').textContent = details.current_file || '';
        $('now-facts').innerHTML = facts.map(f => '<div><dt>' + esc(f[0]) + '</dt><dd>' + esc(f[1]) + '</dd></div>').join('');
    }

    function updateLock() {
        getJSON('/api/lock-status').then(lock => {
            state.lock = lock;
            const notice = $('lock-notice');
            if (lock.exists && lock.stale) {
                notice.hidden = false;
                notice.textContent = 'The index is locked by a process that is no longer running (PID ' + (lock.pid || 'unknown') +
                    ', ' + Math.round(lock.age_minutes || 0) + ' min old). Indexing may be stuck until the lock clears.';
            } else {
                notice.hidden = true;
            }
        }).catch(() => {});
    }

    /* ---------- Totals ---------- */
    function updateStats() {
        getJSON('/api/stats').then(stats => {
            $('total-books').textContent = fmt(stats.total_books);
            $('total-chunks').textContent = fmt(stats.total_chunks);
            $('pending').textContent = fmt(stats.pending_pdfs);
            $('failed-count').textContent = fmt(stats.failed_pdfs);
            $('thin-books').textContent = fmt(stats.thin_books);
            $('books-hint').textContent = stats.total_files ? 'of ' + fmt(stats.total_files) + ' files in the library' : ' ';
            $('library-path').textContent = stats.library_path || '';
            $('failed-tile').classList.toggle('bad', stats.failed_pdfs > 0);
            $('thin-tile').classList.toggle('warn', stats.thin_books > 0);
            $('emails-tile').hidden = !(stats.total_emails > 0);
            $('total-emails').textContent = fmt(stats.total_emails);
            $('tab-indexed-count').textContent = fmt(stats.total_books + (stats.total_emails || 0));
            $('tab-failed-count').textContent = fmt(stats.failed_pdfs);
        }).catch(() => { $('offline-notice').hidden = false; });
    }

    /* ---------- Indexed documents ---------- */
    const COLUMNS = [
        { key: 'name', label: 'Document' },
        { key: 'type', label: 'Type' },
        { key: 'pages', label: 'Pages with text', num: true },
        { key: 'chunks', label: 'Passages', num: true },
        { key: 'indexed_at', label: 'Indexed' },
    ];

    function loadBooks() {
        const params = new URLSearchParams({ page: state.page, sort: state.sort, dir: state.dir });
        if (state.search) params.set('search', state.search);
        if (state.thinOnly) params.set('filter', 'thin');
        getJSON('/api/books?' + params).then(renderBooks).catch(() => {
            $('books-table').innerHTML = '<div class="empty">The document list could not be loaded.</div>';
        });
    }

    function renderBooks(data) {
        state.totalPages = Math.max(data.total_pages, 1);
        const filtered = state.search || state.thinOnly;
        $('result-count').textContent = filtered ? fmt(data.total_books) + (data.total_books === 1 ? ' match' : ' matches') : '';

        if (!data.books.length) {
            $('books-table').innerHTML = '<div class="empty">' + (filtered ? 'No documents match this filter.' : 'Nothing has been indexed yet.') + '</div>';
            $('pager').hidden = true;
            return;
        }

        let html = '<table><thead><tr>';
        COLUMNS.forEach(col => {
            const arrow = state.sort === col.key ? (state.dir === 'asc' ? '▲' : '▼') : '';
            html += '<th class="' + (col.num ? 'num' : '') + '"><button data-sort="' + col.key + '">' + col.label +
                    ' <span class="arrow">' + arrow + '</span></button></th>';
        });
        html += '<th></th></tr></thead><tbody>';

        data.books.forEach(book => {
            const parts = splitPath(book.path);
            const isPdf = book.type === 'PDF';
            const pages = (isPdf || book.pages > 1) ? fmt(book.pages) : '–';
            html += '<tr>' +
                '<td><div class="doc-name">' + esc(parts.name) + '</div>' +
                    (parts.folder ? '<div class="doc-folder">' + esc(parts.folder) + '</div>' : '') + '</td>' +
                '<td><span class="tag">' + esc(book.type) + '</span></td>' +
                '<td class="num">' + pages + '</td>' +
                '<td class="num">' + fmt(book.chunks) + (book.thin ? ' <span class="tag warn" title="Far less text than a file of this size should have. It is probably a scan.">Low text</span>' : '') + '</td>' +
                '<td class="nowrap muted">' + esc(when(book.indexed_at)) + '</td>' +
                '<td class="actions">' + (book.thin ? '<button class="btn small" data-action="ocr" data-path="' + esc(book.path) + '">Run OCR</button>' : '') + '</td>' +
                '</tr>';
        });
        html += '</tbody></table>';
        $('books-table').innerHTML = html;

        const first = (data.page - 1) * data.per_page + 1;
        const last = Math.min(data.page * data.per_page, data.total_books);
        $('pager').hidden = false;
        $('pager-range').textContent = fmt(first) + '–' + fmt(last) + ' of ' + fmt(data.total_books);
        $('pager-page').textContent = 'Page ' + fmt(data.page) + ' of ' + fmt(state.totalPages);
        $('prev-page').disabled = data.page <= 1;
        $('next-page').disabled = data.page >= state.totalPages;
    }

    /* ---------- Failed documents ---------- */
    function loadFailed() {
        getJSON('/api/books/failed').then(renderFailed).catch(() => {
            $('failed-list').innerHTML = '<div class="empty">The failed list could not be loaded.</div>';
        });
    }

    function renderFailed(failed) {
        const entries = Object.entries(failed);
        if (!entries.length) {
            $('failed-list').innerHTML = '<div class="empty">No failed documents.</div>';
            return;
        }
        const groups = {};
        entries.forEach(([path, info]) => {
            const reason = info.reason || 'Other error';
            (groups[reason] = groups[reason] || { help: info.reason_help || '', items: [] }).items.push([path, info]);
        });
        const ordered = Object.entries(groups).sort((a, b) => b[1].items.length - a[1].items.length);

        let html = '';
        ordered.forEach(([reason, group]) => {
            html += '<div class="group-head">' + esc(reason) + '<span class="count">' + fmt(group.items.length) + '</span></div>';
            if (group.help) html += '<div class="group-help">' + esc(group.help) + '</div>';
            html += '<div class="table-wrap"><table class="failed-table"><tbody>';
            group.items.sort((a, b) => a[0].localeCompare(b[0])).forEach(([path, info]) => {
                const parts = splitPath(path);
                const skipped = info.error === 'Skipped by user';
                const date = info.failed_at || info.skipped_at || info.cleaned_at;
                html += '<tr>' +
                    '<td><div class="doc-name">' + esc(parts.name) + '</div>' +
                        (parts.folder ? '<div class="doc-folder">' + esc(parts.folder) + '</div>' : '') +
                        '<div class="err" title="' + esc(info.error) + '">' + esc(String(info.error_short || info.error || '').slice(0, 160)) + '</div></td>' +
                    '<td class="when nowrap muted">' + (date ? esc(when(date)) : '') + '</td>' +
                    '<td class="actions">' +
                        '<button class="btn small" data-action="retry" data-path="' + esc(path) + '">Retry</button>' +
                        (skipped ? '' : '<button class="btn small" data-action="skip" data-path="' + esc(path) + '">Skip</button>') +
                        (fileType(path) === 'PDF' ? '<button class="btn small" data-action="ocr" data-path="' + esc(path) + '">Run OCR</button>' : '') +
                    '</td></tr>';
            });
            html += '</tbody></table></div>';
        });
        $('failed-list').innerHTML = html;
    }

    /* ---------- Actions ---------- */
    function post(url, body) {
        const options = { method: 'POST' };
        if (body) { options.headers = { 'Content-Type': 'application/json' }; options.body = JSON.stringify(body); }
        return getJSON(url, options);
    }

    function refreshLists() { updateStats(); loadFailed(); loadBooks(); }

    function runAction(button) {
        const path = button.dataset.path;
        const name = splitPath(path).name;
        const action = button.dataset.action;

        if (action === 'retry') {
            post('/api/retry/' + encodeURIComponent(path)).then(r => { toast(r.message || 'Retry requested.'); refreshLists(); })
                .catch(e => toast('Retry failed: ' + e));
        } else if (action === 'skip') {
            if (!confirm('Skip "' + name + '"? It stays on the failed list and is not retried automatically.')) return;
            post('/api/skip/' + encodeURIComponent(path)).then(r => { toast(r.message || 'Skipped.'); refreshLists(); })
                .catch(e => toast('Skip failed: ' + e));
        } else if (action === 'ocr') {
            if (!confirm('Run OCR on "' + name + '"? This can take several minutes.')) return;
            button.disabled = true;
            button.textContent = 'Running OCR…';
            post('/api/ocr', { book_name: path, book_path: '' }).then(r => {
                if (r.status === 'success') toast('OCR finished for ' + name + '. It will be indexed again automatically.');
                else if (r.status === 'skipped') toast(name + ' has already been through OCR.');
                else toast('OCR failed for ' + name + ': ' + (r.error || 'unknown error'));
                refreshLists();
            }).catch(e => toast('OCR failed: ' + e)).finally(() => { button.disabled = false; button.textContent = 'Run OCR'; });
        }
    }

    function showTab(tab) {
        state.tab = tab;
        $('tab-indexed').setAttribute('aria-selected', tab === 'indexed');
        $('tab-failed').setAttribute('aria-selected', tab === 'failed');
        $('indexed-view').hidden = tab !== 'indexed';
        $('failed-view').hidden = tab !== 'failed';
        if (tab === 'failed') loadFailed(); else loadBooks();
    }

    /* ---------- Wiring ---------- */
    document.querySelectorAll('.tab').forEach(tab => tab.addEventListener('click', () => showTab(tab.dataset.tab)));
    $('failed-tile').addEventListener('click', () => showTab('failed'));
    $('thin-tile').addEventListener('click', () => {
        state.thinOnly = true; $('thin-only').checked = true; state.page = 1; showTab('indexed');
    });
    $('thin-only').addEventListener('change', e => { state.thinOnly = e.target.checked; state.page = 1; loadBooks(); });

    let searchTimer;
    $('search-input').addEventListener('input', e => {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(() => { state.search = e.target.value.trim(); state.page = 1; loadBooks(); }, 250);
    });
    $('prev-page').addEventListener('click', () => { if (state.page > 1) { state.page--; loadBooks(); } });
    $('next-page').addEventListener('click', () => { if (state.page < state.totalPages) { state.page++; loadBooks(); } });

    document.addEventListener('click', e => {
        const sortButton = e.target.closest('button[data-sort]');
        if (sortButton) {
            const key = sortButton.dataset.sort;
            if (state.sort === key) state.dir = state.dir === 'asc' ? 'desc' : 'asc';
            else { state.sort = key; state.dir = (key === 'name' || key === 'type') ? 'asc' : 'desc'; }
            state.page = 1;
            loadBooks();
            return;
        }
        const actionButton = e.target.closest('button[data-action]');
        if (actionButton) runAction(actionButton);
    });

    $('pause-btn').addEventListener('click', () => {
        post('/api/pause').then(r => { if (r.status !== 'success') toast('Could not pause: ' + r.message); updateStatus(); })
            .catch(e => toast('Could not pause: ' + e));
    });
    $('resume-btn').addEventListener('click', () => {
        post('/api/resume').then(r => { if (r.status === 'error') toast('Could not resume: ' + r.message); updateStatus(); })
            .catch(e => toast('Could not resume: ' + e));
    });

    // Links such as /#failed and /#low-text open straight on that view
    if (location.hash === '#failed') showTab('failed');
    else if (location.hash === '#low-text') $('thin-tile').click();
    else loadBooks();
    updateStatus(); updateStats(); updateLock();
    setInterval(updateStatus, 2000);
    setInterval(updateStats, 10000);
    setInterval(updateLock, 5000);
    setInterval(() => {
        if (!state.indexing) return;
        if (state.tab === 'indexed' && !state.search && !state.thinOnly) loadBooks();
    }, 10000);
</script>
</body>
</html>
"""

@app.route('/')
def index():
    """Serve the main monitoring page"""
    return render_template_string(HTML_TEMPLATE)

@app.route('/api/status')
def api_status():
    """Get current indexing status"""
    status_data = {"status": "idle", "timestamp": datetime.now().isoformat()}
    
    if os.path.exists(STATUS_FILE):
        try:
            with open(STATUS_FILE, 'r') as f:
                status_data = json.load(f)
        except:
            pass
    
    # Add detailed progress information if available
    progress_file = os.path.join(DB_DIR, "indexing_progress.json")
    if os.path.exists(progress_file):
        try:
            with open(progress_file, 'r') as f:
                progress_data = json.load(f)
                if 'details' not in status_data:
                    status_data['details'] = {}
                status_data['details']['stage'] = progress_data.get('stage', 'unknown')
                status_data['details']['chunks_generated'] = progress_data.get('chunks_generated')
                status_data['details']['current_batch'] = progress_data.get('current_page')
                status_data['details']['total_pages'] = progress_data.get('total_pages')
                # Include current_file from progress if not already set
                if progress_data.get('current_file') and not status_data['details'].get('current_file'):
                    status_data['details']['current_file'] = progress_data['current_file']
        except:
            pass
    
    return jsonify(status_data)

@app.route('/api/stats')
def api_stats():
    """Get library statistics"""
    stats = {
        'total_books': 0,
        'total_chunks': 0,
        'failed_pdfs': 0,
        'pending_pdfs': 0,
        'total_emails': 0,
        'email_attachments': 0,
        'thin_books': 0,
        'library_path': BOOKS_DIR
    }

    # Count indexed books and emails separately
    if os.path.exists(INDEX_FILE):
        try:
            with open(INDEX_FILE, 'r') as f:
                book_index = json.load(f)

                # Separate documents and emails
                for path, entry in book_index.items():
                    if path.endswith(('.emlx', '.eml')) or entry.get('type') == 'email':
                        stats['total_emails'] += 1
                    else:
                        stats['total_books'] += 1
                    stats['total_chunks'] += entry.get('chunks', 0)
                    if is_thin(path, entry):
                        stats['thin_books'] += 1
        except Exception as e:
            print(f"Error reading book index: {e}")

    # Count failed PDFs
    if os.path.exists(FAILED_PDFS_FILE):
        try:
            with open(FAILED_PDFS_FILE, 'r') as f:
                failed_pdfs = json.load(f)
                stats['failed_pdfs'] = len(failed_pdfs)
        except:
            pass
    
    # Count pending PDFs - use session data during active indexing for accuracy
    try:
        # Check for active indexing session with detailed progress
        session_remaining = None
        if os.path.exists(STATUS_FILE):
            try:
                with open(STATUS_FILE, 'r') as f:
                    status_data = json.load(f)
                    if (status_data.get('status') == 'indexing' and 
                        'details' in status_data and 
                        'progress' in status_data['details']):
                        
                        details = status_data['details']
                        progress_parts = details['progress'].split('/')
                        if len(progress_parts) == 2:
                            total_session = int(progress_parts[1])
                            success_session = details.get('success', 0)
                            failed_session = details.get('failed', 0)
                            # Calculate remaining: total - success - failed - currently_processing
                            session_remaining = max(0, total_session - success_session - failed_session - 1)
            except:
                pass
        
        if session_remaining is not None:
            # During active indexing, use real-time session progress
            stats['pending_pdfs'] = session_remaining
        else:
            # When idle, use file system calculation
            # When idle, compare the supported files on disk with both lists
            known = set(load_json(INDEX_FILE)) | set(load_json(FAILED_PDFS_FILE))
            total_files = 0
            pending = 0
            for root, dirs, files in os.walk(BOOKS_DIR):
                dirs[:] = [d for d in dirs if not d.startswith('.')]
                for name in files:
                    # Skip hidden files and Office lock files (~$name.docx)
                    if name.startswith(('.', '~$')) or not name.lower().endswith(SUPPORTED_EXTENSIONS):
                        continue
                    total_files += 1
                    if os.path.relpath(os.path.join(root, name), BOOKS_DIR) not in known:
                        pending += 1
            stats['pending_pdfs'] = pending
            stats['total_files'] = total_files
    except:
        pass
    
    return jsonify(stats)

@app.route('/api/lock-status')
def api_lock_status():
    """Get lock status information"""
    lock_info = {
        'exists': os.path.exists(LOCK_FILE),
        'stale': False,
        'pid': None,
        'age_minutes': 0
    }
    
    if lock_info['exists']:
        try:
            # Get file age
            mtime = os.path.getmtime(LOCK_FILE)
            lock_info['age_minutes'] = (datetime.now().timestamp() - mtime) / 60
            
            # Try to read PID
            with open(LOCK_FILE, 'r') as f:
                lines = f.readlines()
                if lines:
                    lock_info['pid'] = int(lines[0].strip())
                    
                    # Check if process is alive
                    try:
                        os.kill(lock_info['pid'], 0)
                    except ProcessLookupError:
                        lock_info['stale'] = True
                    except:
                        pass
            
            # Only consider a lock stale if the owning process is dead
            # (handled above). Long embedding operations can hold the lock
            # for 30+ minutes, so age alone is not a reliable indicator.
                
        except:
            pass
    
    return jsonify(lock_info)

@app.route('/api/books')
def api_books():
    """Get paginated list of indexed books"""
    page = int(request.args.get('page', 1))
    per_page = 50
    search = request.args.get('search', '').lower()
    sort_key = request.args.get('sort', 'name')
    descending = request.args.get('dir', 'asc') == 'desc'
    thin_only = request.args.get('filter') == 'thin'

    books = []
    
    if os.path.exists(INDEX_FILE):
        try:
            with open(INDEX_FILE, 'r') as f:
                book_index = json.load(f)
                
                for path, info in book_index.items():
                    book_name = os.path.basename(path)
                    
                    # Apply search filter
                    if search and search not in book_name.lower() and search not in path.lower():
                        continue
                    
                    thin = is_thin(path, info)
                    if thin_only and not thin:
                        continue

                    books.append({
                        'name': book_name,
                        'path': path,
                        'type': os.path.splitext(path)[1].lstrip('.').upper(),
                        'thin': thin,
                        'pages': info.get('pages', 0),
                        'chunks': info.get('chunks', 0),
                        'indexed_at': info.get('indexed_at', ''),
                        'hash': info.get('hash', '')
                    })
        except:
            pass
    
    if sort_key in ('pages', 'chunks'):
        books.sort(key=lambda x: (x[sort_key] or 0, x['name'].lower()), reverse=descending)
    elif sort_key in ('type', 'indexed_at'):
        books.sort(key=lambda x: (x[sort_key] or '', x['name'].lower()), reverse=descending)
    else:
        books.sort(key=lambda x: (x['name'].lower(), x['path'].lower()), reverse=descending)
    
    # Pagination
    total_books = len(books)
    total_pages = math.ceil(total_books / per_page)
    page = max(1, min(page, max(total_pages, 1)))
    start = (page - 1) * per_page
    end = start + per_page
    paginated_books = books[start:end]
    
    return jsonify({
        'books': paginated_books,
        'page': page,
        'per_page': per_page,
        'total_books': total_books,
        'total_pages': total_pages
    })

@app.route('/api/books/failed')
def api_failed_books():
    """Get detailed list of failed books"""
    failed_books = {}
    
    if os.path.exists(FAILED_PDFS_FILE):
        try:
            with open(FAILED_PDFS_FILE, 'r') as f:
                failed_books = json.load(f)
        except:
            pass

    for details in failed_books.values():
        if isinstance(details, dict):
            error = str(details.get('error') or '')
            details['reason'], details['reason_help'] = classify_failure(error)
            details['error_short'] = shorten_error(error, details.get('full_path'))

    return jsonify(failed_books)

@app.route('/api/retry/<path:book_name>', methods=['POST'])
def api_retry_book(book_name):
    """Retry indexing a failed book"""
    # This endpoint would need to be implemented with actual retry logic
    # For now, just remove from failed list
    
    if os.path.exists(FAILED_PDFS_FILE):
        try:
            with open(FAILED_PDFS_FILE, 'r') as f:
                failed_pdfs = json.load(f)
            
            if book_name in failed_pdfs:
                del failed_pdfs[book_name]

                with open(FAILED_PDFS_FILE, 'w') as f:
                    json.dump(failed_pdfs, f, indent=2)

                # Touch the document file to trigger the filesystem watcher,
                # which will re-scan and pick up the now-unfailed document
                doc_path = os.path.join(BOOKS_DIR, book_name)
                if os.path.exists(doc_path):
                    os.utime(doc_path)

                return jsonify({'success': True, 'message': f'Cleared {book_name} from failed list. Indexer will pick it up automatically.'})
            else:
                return jsonify({'success': False, 'message': 'Book not found in failed list'})
        except Exception as e:
            return jsonify({'success': False, 'message': str(e)})
    
    return jsonify({'success': False, 'message': 'Failed books file not found'})

@app.route('/api/skip/<path:book_name>', methods=['POST'])
def api_skip_book(book_name):
    """Mark a document to be skipped (kept in failed list)"""
    try:
        failed_pdfs = {}
        if os.path.exists(FAILED_PDFS_FILE):
            with open(FAILED_PDFS_FILE, 'r') as f:
                failed_pdfs = json.load(f)

        failed_pdfs[book_name] = {
            'error': 'Skipped by user',
            'cleaned': False,
            'skipped_at': datetime.now().isoformat(),
            'full_path': os.path.join(BOOKS_DIR, book_name)
        }

        with open(FAILED_PDFS_FILE, 'w') as f:
            json.dump(failed_pdfs, f, indent=2)

        return jsonify({'success': True, 'message': f'Marked {book_name} as skipped.'})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)})

@app.route('/api/ocr', methods=['POST'])
def api_ocr_book():
    """Process OCR for a book"""
    try:
        # Import OCR manager lazily to avoid heavy dependencies at module import
        from personal_doc_library.utils.ocr_manager import OCRManager
        
        data = request.json
        book_name = data.get('book_name', '')
        book_path = data.get('book_path', '')
        
        # Find the actual file path
        if not book_path:
            # Try to find the book in failed list or book index
            if os.path.exists(FAILED_PDFS_FILE):
                with open(FAILED_PDFS_FILE, 'r') as f:
                    failed_pdfs = json.load(f)
                    if book_name in failed_pdfs:
                        book_path = os.path.join(BOOKS_DIR, book_name)
            
            if not book_path and os.path.exists(INDEX_FILE):
                with open(INDEX_FILE, 'r') as f:
                    book_index = json.load(f)
                    for path in book_index.keys():
                        if path.endswith(book_name):
                            book_path = os.path.join(BOOKS_DIR, path)
                            break
        
        if not book_path or not os.path.exists(book_path):
            full_path = os.path.join(BOOKS_DIR, book_name)
            if os.path.exists(full_path):
                book_path = full_path
            else:
                return jsonify({'status': 'error', 'error': 'Book file not found'})
        
        # Initialize OCR manager
        manager = OCRManager(BOOKS_DIR, DB_DIR)
        
        # Process OCR
        result = manager.process_ocr(book_path)
        
        return jsonify(result)
        
    except Exception as e:
        return jsonify({'status': 'error', 'error': str(e)})

@app.route('/api/pause', methods=['POST'])
def pause_indexing():
    """Pause the indexing process"""
    pause_file = "/tmp/spiritual_library_index.pause"
    try:
        with open(pause_file, 'w') as f:
            f.write(datetime.now().isoformat())
        return jsonify({
            "status": "success",
            "message": "Indexing paused"
        })
    except Exception as e:
        return jsonify({
            "status": "error",
            "message": str(e)
        }), 500

@app.route('/api/resume', methods=['POST'])
def resume_indexing():
    """Resume the indexing process"""
    pause_file = "/tmp/spiritual_library_index.pause"
    try:
        if os.path.exists(pause_file):
            os.remove(pause_file)
            return jsonify({
                "status": "success",
                "message": "Indexing resumed"
            })
        else:
            return jsonify({
                "status": "info",
                "message": "Indexing was not paused"
            })
    except Exception as e:
        return jsonify({
            "status": "error",
            "message": str(e)
        }), 500

@app.route('/api/pause-status')
def pause_status():
    """Check if indexing is paused"""
    pause_file = "/tmp/spiritual_library_index.pause"
    if os.path.exists(pause_file):
        try:
            with open(pause_file, 'r') as f:
                pause_time = f.read().strip()
            return jsonify({
                "paused": True,
                "pause_time": pause_time
            })
        except:
            return jsonify({
                "paused": True,
                "pause_time": "Unknown"
            })
    else:
        return jsonify({
            "paused": False
        })

def main() -> int:
    """Start the enhanced web monitor."""
    # Allow port to be configured via environment variable
    port = int(os.environ.get('MONITOR_PORT', '8888'))

    print("📚 Starting Enhanced Personal Document Library Web Monitor")
    print(f"📌 Open http://localhost:{port} in your browser")
    print("   Press Ctrl+C to stop")

    app.run(host='0.0.0.0', port=port, debug=False)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
