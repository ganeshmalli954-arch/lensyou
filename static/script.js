// ===== LensYou Master Intelligence Platform Controller =====
// Direction: Quiet luxury + advanced AI interface (Bloomberg-density data platform)

let currentAnalysis = null;
let copilotChatHistory = [];
let isPlayerOpen = false;
let currentPlayerSeconds = 0;
let currentActiveSecond = 0;
let currentFlashcardIdx = 0;
let quizUserScore = 0;
let quizAnsweredCount = 0;
let isAnalyzing = false;
let lastAttemptedUrl = '';
let selectedConceptId = null;

// LocalStorage key for session history (scoped by user ID / guest)
const LEGACY_STORAGE_KEY = 'videolens_history_v1';
let currentUser = null;

function getHistoryStorageKey() {
    return `videolens_history_v1_${currentUser && currentUser.id ? currentUser.id : 'guest'}`;
}

function clearUserLocalHistory(purgeAll = false) {
    try {
        localStorage.removeItem(LEGACY_STORAGE_KEY);
        if (purgeAll) {
            const toRemove = [];
            for (let i = 0; i < localStorage.length; i++) {
                const k = localStorage.key(i);
                if (k && k.startsWith('videolens_history_v1_')) toRemove.push(k);
            }
            toRemove.forEach(k => localStorage.removeItem(k));
        } else {
            localStorage.removeItem(getHistoryStorageKey());
        }
    } catch (e) {}
}

document.addEventListener('DOMContentLoaded', async () => {
    try { localStorage.removeItem(LEGACY_STORAGE_KEY); } catch (e) {}
    setupEventListeners();
    setupCommandPalette();
    updateUsageCounter();
    await loadUserState();
    initHistory();
    checkCookieConsent();
    checkDossierUrlOnLoad();
    const savedRegion = localStorage.getItem('lensyou_region');
    const detectedRegion = savedRegion || detectUserRegion();
    setPricingRegion(detectedRegion === 'usd' ? 'usd' : 'inr');
    fetchRetentionNotification();
    setInterval(updateUsageCounter, 30000);

    const urlParams = new URLSearchParams(window.location.search);
    if (urlParams.get('support') === '1') {
        setTimeout(openSupportModal, 300);
    }

    // Mobile bottom navigation listener
    document.querySelectorAll('.bottom-nav-tab').forEach(tab => {
        tab.addEventListener('click', () => switchMainMode(tab.dataset.mode));
    });

    // Restore sidebar collapsed preference
    if (localStorage.getItem('sidebarCollapsed') === 'true') {
        const sb = document.getElementById('sidebar');
        if (sb) sb.classList.add('collapsed');
    }

    // Keyboard navigation for 3D Flashcards ([Space], [←], [→])
    window.addEventListener('keydown', (e) => {
        const isInputActive = document.activeElement && (
            document.activeElement.tagName === 'INPUT' ||
            document.activeElement.tagName === 'TEXTAREA' ||
            document.activeElement.isContentEditable ||
            Boolean(document.activeElement.closest('.modal-card'))
        );
        if (isInputActive) return;

        const learnPane = document.getElementById('pane-learn');
        const coreLearning = document.getElementById('section-core-learning');
        const flashcardEl = document.getElementById('activeFlashcard');
        const isLearnVisible = (learnPane && (learnPane.classList.contains('active') || window.getComputedStyle(learnPane).display !== 'none')) ||
            (coreLearning && window.getComputedStyle(coreLearning).display !== 'none');

        if (isLearnVisible && flashcardEl) {
            if (e.key === 'ArrowRight') {
                e.preventDefault();
                nextFlashcard();
            } else if (e.key === 'ArrowLeft') {
                e.preventDefault();
                prevFlashcard();
            } else if (e.key === ' ' || e.code === 'Space') {
                e.preventDefault();
                flipCurrentFlashcard();
            }
        }
    });

    initFirstTimeExperience();
});

function setupEventListeners() {
    const form = document.getElementById('analyzeForm');
    const heroInput = document.getElementById('youtubeUrl');
    const clearHeroBtn = document.getElementById('clearHeroInputBtn');
    if (heroInput && clearHeroBtn) {
        heroInput.addEventListener('input', () => {
            clearHeroBtn.style.display = heroInput.value.trim().length > 0 ? 'inline-flex' : 'none';
        });
    }
    if (form) {
        form.addEventListener('submit', (e) => {
            e.preventDefault();
            const url = heroInput ? heroInput.value.trim() : '';
            if (url) {
                handleAnalyzeOrSearch(url);
            }
        });
    }

    // Global Command Palette Shortcut: Ctrl+K or Cmd+K
    window.addEventListener('keydown', (e) => {
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
            e.preventDefault();
            toggleCommandPalette();
        } else if (e.key === 'Escape') {
            closeCommandPalette();
            const drawer = document.getElementById('historyDrawer');
            if (drawer && drawer.classList.contains('open')) toggleHistoryDrawer();
            closeAuthModal();
            closeUpgradeModal();
            closeSupportModal();
            closeShareModal();
            closeEvidenceInspector();
            closePrivacyDataModal();
        }
    });
}

function clearHeroSearchInput() {
    const input = document.getElementById('youtubeUrl');
    const clearBtn = document.getElementById('clearHeroInputBtn');
    if (input) {
        input.value = '';
        input.focus();
    }
    if (clearBtn) clearBtn.style.display = 'none';
    clearSearchResults();
}

// ===== Unified Analyze or Keyword Search Handler =====
function isDirectYouTubeUrl(str) {
    if (!str) return false;
    str = str.trim();
    if (/^[a-zA-Z0-9_-]{11}$/.test(str)) return true;
    return str.includes('youtube.com') || str.includes('youtu.be') || str.includes('/watch') || str.includes('/embed');
}

async function handleAnalyzeOrSearch(query) {
    if (!query) return;
    query = query.trim();
    if (isDirectYouTubeUrl(query)) {
        startAnalysis(query);
    } else {
        await performContentSearch(query);
    }
}

async function performContentSearch(query) {
    hideErrors();
    setAnalyzeButtonLoading(true);
    const btnText = document.getElementById('analyzeBtnText');
    if (btnText) btnText.textContent = 'Searching...';

    try {
        const res = await fetch('/api/search', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ query })
        });
        const data = await res.json();
        setAnalyzeButtonLoading(false);

        if (data.is_direct_video && data.video_id) {
            startAnalysis(data.video_id);
            return;
        }

        renderSearchResults(query, data.results || []);
        renderHistoryDrawers();
    } catch (err) {
        setAnalyzeButtonLoading(false);
        showToast('Search error: ' + err.message, 'error');
    }
}

function renderSearchResults(query, results) {
    const zone = document.getElementById('searchResultsZone');
    const grid = document.getElementById('searchResultsGrid');
    const heading = document.getElementById('searchQueryHeading');

    if (!zone || !grid) return;

    heading.textContent = `Matching Content for "${query}" (${results.length} found)`;

    if (!results.length) {
        grid.innerHTML = `
            <div style="grid-column: 1 / -1; padding: 24px; text-align: center; color: var(--text-muted); background: var(--surface-card); border: 1px solid var(--border); border-radius: 12px;">
                No videos found matching "${escapeHtml(query)}". Try a direct YouTube link or different keywords.
            </div>
        `;
        zone.style.display = 'block';
        zone.scrollIntoView({ behavior: 'smooth', block: 'start' });
        return;
    }

    grid.innerHTML = results.map(r => `
        <div class="search-result-card" style="background:var(--surface-card); border:1px solid var(--border); border-radius:12px; overflow:hidden; display:flex; flex-direction:column; transition:transform 0.2s, border-color 0.2s;">
            <div style="position:relative; aspect-ratio:16/9; background:var(--bg-primary);">
                <img src="${escapeHtml(r.thumbnail_url)}" alt="Thumb" style="width:100%; height:100%; object-fit:cover;" onerror="this.src='/static/logo.svg'">
                ${r.duration ? `<span style="position:absolute; bottom:8px; right:8px; background:rgba(0,0,0,0.8); color:#fff; font-size:11px; padding:2px 6px; border-radius:4px; font-weight:600;">${escapeHtml(r.duration)}</span>` : ''}
            </div>
            <div style="padding:14px; display:flex; flex-direction:column; flex:1; justify-content:space-between; gap:10px;">
                <div>
                    <h4 style="margin:0 0 4px 0; font-size:14px; font-weight:600; color:var(--text-primary); display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden; line-height:1.3;">${escapeHtml(r.title)}</h4>
                    <p style="margin:0; font-size:12px; color:var(--text-muted);">${escapeHtml(r.author || 'YouTube Creator')}</p>
                </div>
                <button onclick="startAnalysis('${escapeHtml(r.video_id)}')" style="width:100%; padding:8px; background:#F5F5F5; border:1px solid #FFFFFF; border-radius:6px; color:#09090B; font-weight:600; font-size:12px; cursor:pointer; display:flex; align-items:center; justify-content:center; gap:6px;">
                    <span>⚡ Analyze Video</span>
                </button>
            </div>
        </div>
    `).join('');

    zone.style.display = 'block';
    zone.scrollIntoView({ behavior: 'smooth', block: 'start' });
    showToast(`Found ${results.length} videos matching "${query}"`, 'success');
}

function clearSearchResults() {
    const zone = document.getElementById('searchResultsZone');
    if (zone) zone.style.display = 'none';
}

// ===== Quick Header Analyze Handler =====
function handleQuickAnalyze() {
    const input = document.getElementById('quickYoutubeUrl');
    const url = input ? input.value.trim() : '';
    if (url) {
        handleAnalyzeOrSearch(url);
    }
}

// ===== FEATURE F14: GUIDED FIRST-TIME UX CONTROLLER =====
const FIRST_VISIT_KEY = 'lensyou_first_visit';
const VIEW_MODE_KEY = 'lensyou_view_mode';

let currentDashboardViewMode = 'core'; // 'core' (executive) or 'advanced'

function initFirstTimeExperience() {
    const isFirstVisit = localStorage.getItem(FIRST_VISIT_KEY) === null;
    const banner = document.getElementById('firstTimeOnboardingBanner');
    const tooltip = document.getElementById('firstTimeInputTooltip');

    if (isFirstVisit) {
        if (banner) banner.style.display = 'block';
        if (tooltip) tooltip.style.display = 'flex';
        currentDashboardViewMode = 'core';
    } else {
        if (banner) banner.style.display = 'none';
        if (tooltip) tooltip.style.display = 'none';
        const savedMode = localStorage.getItem(VIEW_MODE_KEY);
        if (savedMode === 'advanced') {
            currentDashboardViewMode = 'advanced';
        }
    }

    // Dismiss tooltip on input focus or interaction
    const input = document.getElementById('youtubeUrl');
    if (input) {
        input.addEventListener('focus', () => hideFirstTimeTooltip());
        input.addEventListener('input', () => hideFirstTimeTooltip());
    }
}

function dismissFirstTimeGuide() {
    localStorage.setItem(FIRST_VISIT_KEY, 'dismissed');
    const banner = document.getElementById('firstTimeOnboardingBanner');
    if (banner) {
        banner.style.opacity = '0';
        banner.style.transform = 'translateY(-8px)';
        banner.style.transition = 'all 0.25s ease';
        setTimeout(() => { banner.style.display = 'none'; }, 250);
    }
    hideFirstTimeTooltip();
}

function hideFirstTimeTooltip() {
    const tooltip = document.getElementById('firstTimeInputTooltip');
    if (tooltip && tooltip.style.display !== 'none') {
        tooltip.style.opacity = '0';
        tooltip.style.transition = 'opacity 0.2s ease';
        setTimeout(() => { tooltip.style.display = 'none'; }, 200);
    }
}

// ===== FEATURE F15: VIEW SEGREGATION CONTROLLER =====
let isAdvancedToolsExpanded = false;
let currentAdvancedSubtool = 'graph';

function setDashboardViewMode(mode) {
    currentDashboardViewMode = mode;
    localStorage.setItem(VIEW_MODE_KEY, mode);

    const btnCore = document.getElementById('btnViewCore');
    const btnAdv = document.getElementById('btnViewAdvanced');
    const notice = document.getElementById('densityModeNotice');

    if (btnCore) btnCore.classList.toggle('active', mode === 'core');
    if (btnAdv) btnAdv.classList.toggle('active', mode === 'advanced');

    const advancedSections = document.querySelectorAll('.advanced-analytical-tool');
    advancedSections.forEach(sec => {
        if (mode === 'core') {
            sec.classList.add('collapsed');
        } else {
            sec.classList.remove('collapsed');
        }
    });

    if (notice) {
        notice.innerHTML = mode === 'core' 
            ? '<span class="density-notice-pill">✦ Executive View: Advanced tools collapsed</span>'
            : '<span class="density-notice-pill active">🔬 Full Research View: All tools expanded</span>';
    }

    toggleAdvancedResearchTools(mode === 'advanced');
}

function toggleAdvancedTool(elementId) {
    const el = document.getElementById(elementId);
    if (el) {
        el.classList.toggle('collapsed');
    }
}

function toggleAdvancedResearchTools(forceState = null) {
    const drawer = document.getElementById('advancedToolsDrawerContent');
    const header = document.getElementById('advancedToolsToggleCard');
    const btnText = document.getElementById('advancedToggleBtnText');
    const arrow = document.getElementById('advancedToggleArrow');
    
    if (!drawer) return;

    if (forceState !== null) {
        isAdvancedToolsExpanded = forceState;
    } else {
        isAdvancedToolsExpanded = !isAdvancedToolsExpanded;
    }

    if (isAdvancedToolsExpanded) {
        drawer.style.display = 'block';
        if (header) {
            header.setAttribute('aria-expanded', 'true');
            header.classList.add('expanded');
        }
        if (btnText) btnText.textContent = 'Collapse Advanced Tools';
        if (arrow) arrow.textContent = '▲';
        
        if (currentAdvancedSubtool === 'graph') {
            window.dispatchEvent(new Event('resize'));
        }
    } else {
        drawer.style.display = 'none';
        if (header) {
            header.setAttribute('aria-expanded', 'false');
            header.classList.remove('expanded');
        }
        if (btnText) btnText.textContent = 'Explore Advanced Tools';
        if (arrow) arrow.textContent = '▼';
    }
}

function ensureAdvancedToolsExpanded(targetElementId = null) {
    if (!isAdvancedToolsExpanded) {
        toggleAdvancedResearchTools(true);
    }
    
    if (targetElementId) {
        if (['section-videomap', 'section-multitrack', 'entitiesPeopleList', 'visualMomentsGrid', 'section-entities', 'section-visualmoments', 'section-scorecard'].includes(targetElementId)) {
            switchAdvancedSubtool('graph');
        } else if (['speakersGrid', 'quotesList', 'repetitionsList', 'section-speakers', 'section-quotes', 'section-repetitions'].includes(targetElementId)) {
            switchAdvancedSubtool('speakers');
        } else if (['contradictionsList', 'claimsList', 'section-contradictions', 'section-claims'].includes(targetElementId)) {
            switchAdvancedSubtool('contradictions');
        } else if (['copilotMessages', 'copilotQueryInput', 'compareMatrixTable', 'section-copilot', 'section-compare'].includes(targetElementId)) {
            switchAdvancedSubtool('copilot');
        } else if (['studyNotesContainer', 'definitionsGrid', 'viralClipsGrid', 'section-notes', 'section-clips', 'section-exports'].includes(targetElementId)) {
            switchAdvancedSubtool('exports');
        }
    }
}

function switchAdvancedSubtool(subtoolKey) {
    currentAdvancedSubtool = subtoolKey;
    document.querySelectorAll('.advanced-subnav-btn').forEach(btn => {
        btn.classList.toggle('active', btn.getAttribute('data-subtool') === subtoolKey);
    });
    document.querySelectorAll('.advanced-subtool-panel').forEach(panel => {
        panel.classList.toggle('active', panel.id === 'subtool-panel-' + subtoolKey);
    });

    if (subtoolKey === 'graph') {
        window.dispatchEvent(new Event('resize'));
    }
}

// ===== Screen Routing =====
function showScreen(screenId) {
    const screens = ['landingScreen', 'loadingScreen', 'dashboardScreen'];
    screens.forEach(id => {
        const el = document.getElementById(id);
        if (el) el.style.display = (id === screenId + 'Screen') ? 'block' : 'none';
    });

    const sidebar = document.getElementById('sidebar');
    if (sidebar) {
        sidebar.style.display = (screenId === 'dashboard') ? 'flex' : 'none';
    }

    // Header Quick URL Bar toggle
    const navCenter = document.getElementById('navCenterZone');
    if (navCenter) {
        if (screenId === 'dashboard') {
            navCenter.classList.remove('hidden');
            navCenter.style.display = 'flex';
        } else {
            navCenter.classList.add('hidden');
            navCenter.style.display = 'none';
        }
    }

    if (screenId === 'dashboard') {
        setDashboardViewMode(currentDashboardViewMode);
    }

    window.scrollTo({ top: 0, behavior: 'smooth' });
}

function startNewAnalysis() {
    hideErrors();
    const input = document.getElementById('youtubeUrl');
    if (input) {
        input.value = '';
        setTimeout(() => input.focus(), 80);
    }
    showScreen('landing');
}

function promptNewAnalysis() {
    closeCommandPalette();
    startNewAnalysis();
}

function pasteQuickUrl(url) {
    const input = document.getElementById('youtubeUrl');
    if (input) {
        input.value = url;
        startAnalysis(url);
    }
}

function scrollToElement(elementId) {
    ensureAdvancedToolsExpanded(elementId);
    const el = document.getElementById(elementId);
    if (el) {
        setTimeout(() => {
            el.scrollIntoView({ behavior: 'smooth', block: 'start' });
        }, 120);
    }
}

// ===== Error & Loading State Management =====
function hideErrors() {
    const landingErr = document.getElementById('landingErrorBox');
    if (landingErr) {
        landingErr.textContent = '';
        landingErr.style.display = 'none';
    }
    const pipeErr = document.getElementById('pipelineErrorContainer');
    if (pipeErr) {
        pipeErr.style.display = 'none';
    }
}

function showPipelineError(msg) {
    let cleanMsg = msg || 'An error occurred during analysis.';
    if (typeof cleanMsg === 'string') {
        if (cleanMsg.includes('503') || cleanMsg.includes('UNAVAILABLE') || cleanMsg.toLowerCase().includes('high demand')) {
            cleanMsg = "Google AI is currently experiencing a temporary global demand spike. Please wait a few moments and click 'Try Again'.";
        } else if (cleanMsg.includes('429') || cleanMsg.includes('RESOURCE_EXHAUSTED')) {
            cleanMsg = "API quota or rate limit reached. Please wait a moment and click 'Try Again'.";
        } else if (cleanMsg.includes('TranscriptsDisabled') || cleanMsg.includes('No transcript')) {
            cleanMsg = "Could not retrieve captions for this video. Subtitles may be disabled by the creator.";
        }
    }
    const pipeErr = document.getElementById('pipelineErrorContainer');
    const pipeMsg = document.getElementById('pipelineErrorMessage');
    if (pipeErr && pipeMsg) {
        pipeMsg.textContent = cleanMsg;
        pipeErr.style.display = 'block';
    }
    const landingErr = document.getElementById('landingErrorBox');
    if (landingErr) {
        landingErr.textContent = '❌ ' + cleanMsg;
        landingErr.style.display = 'block';
    }
}

function retryLastAnalysis() {
    if (lastAttemptedUrl) {
        hideErrors();
        startAnalysis(lastAttemptedUrl);
    } else {
        returnToLanding();
    }
}

function returnToLanding() {
    hideErrors();
    const input = document.getElementById('youtubeUrl');
    if (input && lastAttemptedUrl) {
        input.value = lastAttemptedUrl;
    }
    showScreen('landing');
    if (input) setTimeout(() => input.focus(), 80);
}

function setAnalyzeButtonLoading(loading) {
    const btn = document.getElementById('analyzeSubmitBtn');
    const txt = document.getElementById('analyzeBtnText');
    if (btn) btn.disabled = loading;
    if (txt) txt.textContent = loading ? 'Analyzing...' : 'Analyze Video';
}

// ===== Clean Text & Inline Markdown Formatting Helpers =====
function formatCleanText(str) {
    if (!str) return '';
    return String(str)
        .replace(/^[\s#*>\-_]+/, '')
        .replace(/[\s#*]+$/, '')
        .replace(/\*\*([^*]+)\*\*/g, '$1')
        .replace(/\*\*/g, '')
        .trim();
}

function formatRichMarkdown(rawText) {
    if (!rawText) return '';
    let text = String(rawText).trim();

    // Convert markdown horizontal rules
    text = text.replace(/^(?:---|___|\*\*\*)\s*$/gm, '<hr class="md-divider">');

    // Convert markdown headings (deep to shallow)
    text = text.replace(/^######\s*(.+)$/gm, '<h6 class="md-heading-4">$1</h6>');
    text = text.replace(/^#####\s*(.+)$/gm, '<h5 class="md-heading-4">$1</h5>');
    text = text.replace(/^####\s*(.+)$/gm, '<h4 class="md-heading-4">$1</h4>');
    text = text.replace(/^###\s*(.+)$/gm, '<h3 class="md-heading-3">$1</h3>');
    text = text.replace(/^##\s*(.+)$/gm, '<h3 class="md-heading-3">$1</h3>');
    text = text.replace(/^#\s*(.+)$/gm, '<h3 class="md-heading-3">$1</h3>');

    // Strip any lingering hashtag prefixes at start of line
    text = text.replace(/^#+\s*/gm, '');

    // Convert bold **text** to <strong>text</strong>
    text = text.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');

    // Convert inline code
    text = text.replace(/`([^`]+)`/g, '<code class="chat-code">$1</code>');

    // Convert [MM:SS] or [HH:MM:SS] timestamps to clickable pills
    text = text.replace(/\[(\d{1,2}:\d{2}(?::\d{2})?)\]/g, (match, timeStr) => {
        const sec = parseTimestampToSeconds(timeStr);
        return `<button class="timestamp-pill" onclick="jumpToSecond(${sec})" title="Jump to ${timeStr} in video">▶ ${timeStr}</button>`;
    });

    // Line-by-line list and paragraph processor
    const lines = text.split('\n');
    let inUl = false;
    let inOl = false;
    const processed = [];

    for (let rawLine of lines) {
        let line = rawLine.trim();
        if (!line) {
            if (inUl) { processed.push('</ul>'); inUl = false; }
            if (inOl) { processed.push('</ol>'); inOl = false; }
            continue;
        }

        const bulletMatch = line.match(/^[\*\-]\s+(.+)$/);
        const numMatch = line.match(/^(\d+)\.\s+(.+)$/);

        if (bulletMatch) {
            if (!inUl) {
                if (inOl) { processed.push('</ol>'); inOl = false; }
                processed.push('<ul class="md-list">');
                inUl = true;
            }
            processed.push('<li>' + bulletMatch[1] + '</li>');
        } else if (numMatch) {
            if (!inOl) {
                if (inUl) { processed.push('</ul>'); inUl = false; }
                processed.push('<ol class="md-ol">');
                inOl = true;
            }
            processed.push('<li>' + numMatch[2] + '</li>');
        } else {
            if (inUl) { processed.push('</ul>'); inUl = false; }
            if (inOl) { processed.push('</ol>'); inOl = false; }
            if (line.startsWith('<h') || line.startsWith('<hr') || line.startsWith('<blockquote') || line.startsWith('<table')) {
                processed.push(line);
            } else {
                processed.push('<p class="md-p">' + line + '</p>');
            }
        }
    }
    if (inUl) processed.push('</ul>');
    if (inOl) processed.push('</ol>');

    return processed.join('');
}

function formatInlineMarkdown(str) {
    if (!str) return '';
    let s = escapeHtml(str);
    // Convert bold **text** to <strong>text</strong>
    s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
    s = s.replace(/\*\*/g, '');
    return s;
}

function toggleMoreCapabilities() {
    const grid = document.getElementById('moreCapabilitiesGrid');
    const arrow = document.getElementById('moreCapabilitiesArrow');
    if (!grid) return;
    const isHidden = grid.style.display === 'none' || !grid.style.display;
    grid.style.display = isHidden ? 'grid' : 'none';
    if (arrow) arrow.textContent = isHidden ? '▴' : '▾';
}

function toggleSidebarAdvancedTools() {
    const group = document.getElementById('sidebarAdvancedToolsGroup');
    const toggleBtn = document.getElementById('sidebarAdvancedToggle');
    const arrow = document.getElementById('sidebarAdvancedArrow');
    if (!group) return;
    const isHidden = group.style.display === 'none' || !group.style.display;
    group.style.display = isHidden ? 'flex' : 'none';
    if (toggleBtn) toggleBtn.setAttribute('aria-expanded', isHidden ? 'true' : 'false');
    if (arrow) arrow.textContent = isHidden ? '▾' : '▸';
}

// ===== 3-Mode Primary Navigation & View Modes =====
function switchMainMode(modeKey) {
    // 1. Update Mode Tabs Bar
    document.querySelectorAll('.mode-tab-btn').forEach(btn => {
        btn.classList.toggle('active', btn.getAttribute('data-mode') === modeKey);
    });

    // 2. Update Sidebar Active Mode
    document.querySelectorAll('.sidebar-nav .side-nav-btn[data-mode]').forEach(btn => {
        btn.classList.toggle('active', btn.getAttribute('data-mode') === modeKey);
    });

    // 3. Update Mobile Bottom Nav
    document.querySelectorAll('.bottom-nav-tab[data-mode]').forEach(tab => {
        tab.classList.toggle('active', tab.getAttribute('data-mode') === modeKey);
    });

    const isPrimaryMode = (modeKey === 'understand' || modeKey === 'research' || modeKey === 'learn');

    // 4. Activate Mode Panes cleanly without expanding advanced tools for primary modes
    document.querySelectorAll('.mode-pane').forEach(pane => {
        if (isPrimaryMode) {
            pane.classList.toggle('active', pane.id === 'pane-' + modeKey);
        } else {
            pane.classList.toggle('active', pane.id === 'pane-understand');
        }
    });

    if (isPrimaryMode) {
        return;
    }

    // 5. Secondary / Advanced Tools Routing (create, compare, copilot)
    setDashboardViewMode('advanced');
    ensureAdvancedToolsExpanded();
    if (modeKey === 'create') {
        switchAdvancedSubtool('exports');
    } else if (modeKey === 'compare') {
        switchAdvancedSubtool('copilot');
        populateCompareDropdown();
    } else if (modeKey === 'copilot') {
        switchAdvancedSubtool('copilot');
    }
    const drawerEl = document.getElementById('advancedResearchSection');
    if (drawerEl) drawerEl.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function handleCapCardClick(mode) {
    if (currentAnalysis) {
        switchMainMode(mode);
        showScreen('dashboard');
    } else {
        const input = document.getElementById('youtubeUrl');
        if (input) {
            input.focus();
            input.scrollIntoView({ behavior: 'smooth', block: 'center' });
            showToast(`Paste a YouTube video link to explore ${mode} mode!`, 'info');
        }
    }
}

// ===== FEATURE F16: PROGRESSIVE MODULE DELIVERY CONTROLLER =====
let renderedProgressiveModules = {
    metadata: false,
    transcript: false,
    summary: false,
    chapters: false
};

function resetProgressiveModules() {
    renderedProgressiveModules = {
        metadata: false,
        transcript: false,
        summary: false,
        chapters: false
    };
    const feed = document.getElementById('progressiveDeliveryFeed');
    if (feed) feed.style.display = 'none';
    const countEl = document.getElementById('modulesCompletedCount');
    if (countEl) countEl.textContent = '0 of 4 core modules ready';
    const partialBanner = document.getElementById('partialDeliveryBanner');
    if (partialBanner) partialBanner.style.display = 'none';

    const defaultLabels = {
        Metadata: '✓ Metadata Verified',
        Transcript: '✓ Transcript Resolved',
        Summary: '✓ Executive Summary Ready',
        Chapters: '✓ Timeline & Chapters Ready'
    };
    ['Metadata', 'Transcript', 'Summary', 'Chapters'].forEach(m => {
        const card = document.getElementById('progCard' + m);
        if (card) {
            card.style.display = 'none';
            card.classList.remove('prog-card-pop', 'prog-card-failed');
            const badge = card.querySelector('.prog-card-badge');
            if (badge) {
                badge.textContent = defaultLabels[m];
                badge.style.color = '#22C55E';
            }
        }
    });
}

function _setProgCardStatusBadge(cardEl, status, defaultLabel) {
    if (!cardEl) return;
    const badge = cardEl.querySelector('.prog-card-badge');
    if (!badge) return;
    if (status === 'FAILED') {
        badge.textContent = '✕ Module Failed';
        badge.style.color = '#EF4444';
        cardEl.classList.add('prog-card-failed');
    } else if (status === 'SKIPPED') {
        badge.textContent = '⊘ Skipped';
        badge.style.color = '#F59E0B';
    } else if (status === 'RUNNING') {
        badge.textContent = '● Running...';
        badge.style.color = '#8B7CFF';
    } else {
        badge.textContent = defaultLabel;
        badge.style.color = '#22C55E';
        cardEl.classList.remove('prog-card-failed');
    }
}

function updateProgressiveModulesUI(modules, moduleStatus = null) {
    const mods = (modules && typeof modules === 'object') ? modules : {};
    const mStatus = (moduleStatus && typeof moduleStatus === 'object') ? moduleStatus : null;
    if (!Object.keys(mods).length && !mStatus) return;

    const feed = document.getElementById('progressiveDeliveryFeed');
    let hasAnyModule = false;

    // 1. Metadata Module (Stage 2)
    const metaStatus = mStatus ? mStatus.metadata : null;
    if (mods.metadata && !renderedProgressiveModules.metadata) {
        const m = mods.metadata;
        const card = document.getElementById('progCardMetadata');
        const thumb = document.getElementById('progMetaThumb');
        const title = document.getElementById('progMetaTitle');
        const author = document.getElementById('progMetaAuthor');
        const duration = document.getElementById('progMetaDuration');

        if (card) {
            if (thumb && m.thumbnail_url) thumb.src = m.thumbnail_url;
            if (title && m.title) title.textContent = m.title;
            if (author && (m.author || m.channel)) author.textContent = m.author || m.channel;
            if (duration && m.duration) duration.textContent = m.duration;
            _setProgCardStatusBadge(card, metaStatus || 'COMPLETED', '✓ Metadata Verified');
            card.style.display = 'block';
            card.classList.add('prog-card-pop');
            hasAnyModule = true;
            renderedProgressiveModules.metadata = metaStatus !== 'FAILED' && metaStatus !== 'SKIPPED';

            const dashTitle = document.getElementById('dashTitle');
            const dashAuthor = document.getElementById('dashAuthor');
            const dashDuration = document.getElementById('dashDuration');
            const dashThumb = document.getElementById('dashThumbnail');
            if (dashTitle && m.title) dashTitle.textContent = m.title;
            if (dashAuthor && (m.author || m.channel)) dashAuthor.textContent = m.author || m.channel;
            if (dashDuration && m.duration) dashDuration.textContent = m.duration;
            if (dashThumb && m.thumbnail_url) dashThumb.src = m.thumbnail_url;
        }
    } else if (metaStatus === 'FAILED' || metaStatus === 'SKIPPED') {
        const card = document.getElementById('progCardMetadata');
        if (card) {
            _setProgCardStatusBadge(card, metaStatus, '✓ Metadata Verified');
            card.style.display = 'block';
            hasAnyModule = true;
        }
        renderedProgressiveModules.metadata = false;
    }

    // 2. Transcript Module (Stage 3)
    const trStatus = mStatus ? mStatus.transcript : null;
    if (mods.transcript && !renderedProgressiveModules.transcript && trStatus !== 'FAILED' && trStatus !== 'SKIPPED') {
        const t = mods.transcript;
        const card = document.getElementById('progCardTranscript');
        const count = document.getElementById('progTranscriptCount');
        const preview = document.getElementById('progTranscriptPreview');

        if (card) {
            const segCount = Array.isArray(t) ? t.length : (t.segments ? t.segments.length : 0);
            if (count) count.textContent = `${segCount} segments retrieved`;

            let previewText = '';
            if (Array.isArray(t) && t.length > 0) {
                previewText = t.slice(0, 3).map(s => s.text || '').join(' ');
            } else if (typeof t === 'string') {
                previewText = t.slice(0, 200);
            }
            if (preview && previewText) {
                preview.textContent = `"${previewText.slice(0, 180)}..."`;
            }
            _setProgCardStatusBadge(card, trStatus || 'COMPLETED', '✓ Transcript Resolved');
            card.style.display = 'block';
            card.classList.add('prog-card-pop');
            hasAnyModule = true;
            renderedProgressiveModules.transcript = true;
        }
    } else if (trStatus === 'FAILED' || trStatus === 'SKIPPED') {
        const card = document.getElementById('progCardTranscript');
        const preview = document.getElementById('progTranscriptPreview');
        if (card) {
            _setProgCardStatusBadge(card, trStatus, '✓ Transcript Resolved');
            if (preview) preview.textContent = 'Transcript unavailable for this video.';
            card.style.display = 'block';
            hasAnyModule = true;
        }
        renderedProgressiveModules.transcript = false;
    }

    // 3. Executive Summary Module (Stage 4/5 - supports both modules.summary and modules.overview)
    const sumStatus = mStatus ? mStatus.summary : null;
    const sumMod = mods.summary || mods.overview;
    const sumText = typeof sumMod === 'string' ? sumMod : (sumMod && sumMod.summary ? sumMod.summary : '');
    if (sumMod && sumText && !renderedProgressiveModules.summary && sumStatus !== 'FAILED' && sumStatus !== 'SKIPPED') {
        const card = document.getElementById('progCardSummary');
        const preview = document.getElementById('progSummaryPreview');

        if (card) {
            if (preview) preview.textContent = sumText.slice(0, 240) + (sumText.length > 240 ? '...' : '');
            _setProgCardStatusBadge(card, sumStatus || 'COMPLETED', '✓ Executive Summary Ready');
            card.style.display = 'block';
            card.classList.add('prog-card-pop');
            hasAnyModule = true;
            renderedProgressiveModules.summary = true;

            const dashSummary = document.getElementById('overviewSummaryText');
            if (dashSummary) dashSummary.textContent = sumText;
        }
    } else if (sumStatus === 'FAILED' || sumStatus === 'SKIPPED') {
        const card = document.getElementById('progCardSummary');
        const preview = document.getElementById('progSummaryPreview');
        if (card) {
            _setProgCardStatusBadge(card, sumStatus, '✓ Executive Summary Ready');
            if (preview) preview.textContent = 'Executive summary generation failed or skipped.';
            card.style.display = 'block';
            hasAnyModule = true;
        }
        renderedProgressiveModules.summary = false;
    }

    // 4. Chapters Module (Stage 5/6)
    const chStatus = mStatus ? mStatus.chapters : null;
    if (mods.chapters && !renderedProgressiveModules.chapters && chStatus !== 'FAILED' && chStatus !== 'SKIPPED') {
        const chList = Array.isArray(mods.chapters) ? mods.chapters : (mods.chapters.chapters || []);
        const card = document.getElementById('progCardChapters');
        const count = document.getElementById('progChaptersCount');
        const preview = document.getElementById('progChaptersPreview');

        if (card && chList.length > 0) {
            if (count) count.textContent = `${chList.length} chapters mapped`;
            if (preview) {
                preview.innerHTML = chList.slice(0, 4).map(c => `
                    <span style="font-size:11px; padding:3px 8px; background:rgba(255,255,255,0.06); border:1px solid var(--border); border-radius:12px; color:var(--text-secondary);">
                        ⏱ ${escapeHtml(c.start_time || formatSeconds(c.start_seconds || 0))} ${escapeHtml(c.title || 'Chapter')}
                    </span>
                `).join('');
            }
            _setProgCardStatusBadge(card, chStatus || 'COMPLETED', '✓ Timeline & Chapters Ready');
            card.style.display = 'block';
            card.classList.add('prog-card-pop');
            hasAnyModule = true;
            renderedProgressiveModules.chapters = true;
        }
    } else if (chStatus === 'FAILED' || chStatus === 'SKIPPED') {
        const card = document.getElementById('progCardChapters');
        const preview = document.getElementById('progChaptersPreview');
        if (card) {
            _setProgCardStatusBadge(card, chStatus, '✓ Timeline & Chapters Ready');
            if (preview) preview.innerHTML = '<span style="font-size:12px; color:var(--text-muted);">Chapters unavailable.</span>';
            card.style.display = 'block';
            hasAnyModule = true;
        }
        renderedProgressiveModules.chapters = false;
    }

    // Update live 4-core-modules counter
    const coreKeys = ['metadata', 'transcript', 'summary', 'chapters'];
    let completedCount = 0;
    coreKeys.forEach(k => {
        if (mStatus && mStatus[k]) {
            if (mStatus[k] === 'COMPLETED') completedCount++;
        } else if (renderedProgressiveModules[k]) {
            completedCount++;
        }
    });
    const countEl = document.getElementById('modulesCompletedCount');
    if (countEl) {
        countEl.textContent = `${completedCount} of 4 core modules ready`;
    }

    if (feed && (hasAnyModule || completedCount > 0 || Object.values(renderedProgressiveModules).some(Boolean))) {
        feed.style.display = 'block';
    }
}

// ===== Analysis Pipeline Polling & Progress =====
let pollingInterval = null;
let elapsedTimer = null;
let elapsedSeconds = 0;

function startElapsedTimer() {
    elapsedSeconds = 0;
    const el = document.getElementById('elapsedTime');
    if (el) el.textContent = '00:00';
    if (elapsedTimer) clearInterval(elapsedTimer);
    elapsedTimer = setInterval(() => {
        elapsedSeconds++;
        const m = Math.floor(elapsedSeconds / 60).toString().padStart(2, '0');
        const s = (elapsedSeconds % 60).toString().padStart(2, '0');
        if (el) el.textContent = `${m}:${s}`;
    }, 1000);
}

function stopElapsedTimer() {
    if (elapsedTimer) {
        clearInterval(elapsedTimer);
        elapsedTimer = null;
    }
}

function updatePipelineStageUI(stageNum, stageName, progressPct = null) {
    const fill = document.getElementById('progressBarFill');
    const taskEl = document.getElementById('loadingVideoTitle');
    if (taskEl && stageName) {
        taskEl.textContent = `Stage ${stageNum}/9: ${stageName}...`;
    }
    const pct = (progressPct !== null && progressPct !== undefined && !isNaN(progressPct))
        ? Math.min(100, Math.max(0, Math.round(progressPct)))
        : Math.min(100, Math.round((stageNum / 9) * 100));

    if (fill) fill.style.width = `${pct}%`;

    for (let i = 1; i <= 9; i++) {
        const sEl = document.getElementById('pStep' + i);
        if (sEl) {
            if (i < stageNum) {
                sEl.textContent = '✓';
                sEl.className = 'stage-indicator completed';
            } else if (i === stageNum) {
                sEl.textContent = '●';
                sEl.className = 'stage-indicator active';
            } else {
                sEl.textContent = '○';
                sEl.className = 'stage-indicator';
            }
        }
    }
}

async function startAnalysis(url) {
    if (!url || isAnalyzing) return;
    isAnalyzing = true;
    lastAttemptedUrl = url.trim();

    hideErrors();
    setAnalyzeButtonLoading(true);

    showScreen('loading');
    startElapsedTimer();
    resetProgressiveModules();
    updatePipelineStageUI(1, 'Submitting URL & allocating queue', 5);

    try {
        const response = await fetch('/api/analyze', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ url: lastAttemptedUrl })
        });

        const data = await response.json();

        // Handle Quota Limit Reached
        if (response.status === 402 || (data.error && data.error.includes('Quota exceeded'))) {
            stopElapsedTimer();
            isAnalyzing = false;
            setAnalyzeButtonLoading(false);
            showScreen('landing');
            
            const quota = data.quota_info || {};
            if (quota.plan === 'anonymous') {
                openAuthModal('You have reached the 3 free video limit as a guest. Sign in with Google to get 5 free analyses!');
            } else {
                openUpgradeModal(quota);
            }
            return;
        }

        if (!response.ok || data.error) {
            throw new Error(data.error || 'Failed to start video analysis.');
        }

        const jobId = data.job_id;
        if (!jobId) {
            throw new Error('No job identifier returned by the server.');
        }

        // Begin Polling (with 900ms cadence & immediate check)
        if (pollingInterval) clearInterval(pollingInterval);
        const checkStatus = async () => {
            try {
                const jobRes = await fetch('/api/job/' + jobId);
                if (!jobRes.ok) return;
                const jobData = await jobRes.json();

                const progressPct = (jobData.progress !== undefined && jobData.progress !== null)
                    ? jobData.progress
                    : (jobData.stage ? Math.min(100, Math.round((jobData.stage / 9) * 100)) : 0);

                if (jobData.stage) {
                    updatePipelineStageUI(jobData.stage, jobData.stage_name, progressPct);
                }

                if (jobData.modules || jobData.module_status) {
                    updateProgressiveModulesUI(jobData.modules || {}, jobData.module_status || null);
                }

                const isCompleted = (jobData.status === 'completed' || jobData.status === 'partial') && jobData.result;

                if (isCompleted) {
                    if (pollingInterval) clearInterval(pollingInterval);
                    pollingInterval = null;
                    stopElapsedTimer();
                    const isPartialRes = Boolean(jobData.is_partial || jobData.status === 'partial' || jobData.result._partial || jobData.result._is_partial);
                    updatePipelineStageUI(9, isPartialRes ? 'Partial Dossier Ready' : 'Dossier ready', 100);

                    setTimeout(() => {
                        currentAnalysis = jobData.result;
                        if (jobData.module_status && !currentAnalysis._module_status) {
                            currentAnalysis._module_status = jobData.module_status;
                        }
                        if (jobData.failed_modules && !currentAnalysis._failed_modules) {
                            currentAnalysis._failed_modules = jobData.failed_modules;
                        }
                        if (isPartialRes) {
                            currentAnalysis._is_partial = true;
                            currentAnalysis._partial = true;
                        }
                        saveToHistory(currentAnalysis);
                        renderDashboard(currentAnalysis);
                        showScreen('dashboard');
                        updateUsageCounter();
                        loadUserState();
                        isAnalyzing = false;
                        setAnalyzeButtonLoading(false);

                        if (isPartialRes) {
                            showToast('⚠️ Video analysis ready (partial delivery — available modules preserved)', 'info');
                        }
                    }, 50);

                } else if (jobData.status === 'error' || jobData.status === 'failed') {
                    if (pollingInterval) clearInterval(pollingInterval);
                    pollingInterval = null;
                    stopElapsedTimer();
                    isAnalyzing = false;
                    setAnalyzeButtonLoading(false);
                    if (jobData.result && (jobData.result._meta || jobData.result.video_overview || jobData.result._transcript_sample)) {
                        currentAnalysis = jobData.result;
                        currentAnalysis._is_partial = true;
                        currentAnalysis._partial = true;
                        if (jobData.module_status && !currentAnalysis._module_status) {
                            currentAnalysis._module_status = jobData.module_status;
                        }
                        if (jobData.failed_modules && !currentAnalysis._failed_modules) {
                            currentAnalysis._failed_modules = jobData.failed_modules;
                        }
                        saveToHistory(currentAnalysis);
                        renderDashboard(currentAnalysis);
                        showScreen('dashboard');
                        showToast('⚠️ Partial results preserved despite downstream error.', 'warning');
                    } else {
                        showPipelineError(jobData.error || 'An error occurred during analysis.');
                    }
                }
            } catch (pollErr) {
                console.warn('Poll retry:', pollErr);
            }
        };

        // Check immediately
        await checkStatus();
        if (isAnalyzing) {
            pollingInterval = setInterval(checkStatus, 900);
        }

    } catch (err) {
        stopElapsedTimer();
        isAnalyzing = false;
        setAnalyzeButtonLoading(false);
        const isNetworkErr = err.message.includes('Failed to fetch') || err.message.includes('NetworkError');
        const friendlyMsg = isNetworkErr
            ? `Unable to connect to LensYou server (${window.location.origin}). Please ensure the backend is running.`
            : err.message;
        showPipelineError(friendlyMsg);
        showToast('❌ ' + friendlyMsg, 'error');
    }
}

// ===== Master Render Dashboard =====
function renderDashboard(data) {
    // Show dynamic partial delivery notice if any module failed/skipped
    const partialBanner = document.getElementById('partialDeliveryBanner');
    const isPartial = Boolean(data._partial || data._is_partial || data.is_partial);
    const modStatus = data._module_status || data.module_status || {};
    const failedMods = data._failed_modules || data.failed_modules || {};
    if (partialBanner) {
        if (isPartial) {
            const succeededNames = Object.entries(modStatus)
                .filter(([, st]) => st === 'COMPLETED')
                .map(([k]) => k);
            const failedNames = Object.entries(modStatus)
                .filter(([, st]) => st === 'FAILED' || st === 'SKIPPED')
                .map(([k, st]) => `${k} (${st.toLowerCase()})`);
            Object.keys(failedMods).forEach(k => {
                if (!modStatus[k]) failedNames.push(`${k} (failed)`);
            });
            const bannerText = document.getElementById('partialDeliveryBannerText');
            if (bannerText) {
                const okStr = succeededNames.length
                    ? `Succeeded: ${succeededNames.join(', ')}.`
                    : 'Available sections are shown below.';
                const failStr = failedNames.length
                    ? ` Failed/Skipped: ${failedNames.join(', ')}.`
                    : ' Some auxiliary modules were unavailable.';
                bannerText.innerHTML = `<strong>Partial Delivery:</strong> ${escapeHtml(okStr)}${escapeHtml(failStr)}`;
            }
            partialBanner.style.display = 'flex';
        } else {
            partialBanner.style.display = 'none';
        }
    }

    const meta = data._meta || {};
    const overview = data.video_overview || {};
    const metrics = data.metrics || {};

    // 1. Video Hero Header
    const thumbImg = document.getElementById('dashThumbnail');
    if (thumbImg) {
        thumbImg.src = meta.thumbnail_url || (meta.video_id ? `https://img.youtube.com/vi/${meta.video_id}/hqdefault.jpg` : '/static/logo.svg');
    }
    document.getElementById('dashTitle').textContent = meta.title || overview.title || 'YouTube Video';
    document.getElementById('dashAuthor').textContent = meta.author || overview.channel || '—';
    document.getElementById('dashDuration').textContent = meta.duration || metrics.duration || 'N/A';

    document.getElementById('dashCategory').textContent = overview.category || '—';
    const conf = (typeof overview.content_type_confidence === 'number')
        ? ` (${overview.content_type_confidence <= 1 ? Math.round(overview.content_type_confidence * 100) : Math.round(overview.content_type_confidence)}% conf)`
        : '';
    document.getElementById('dashContentType').textContent = (overview.content_type || '—') + conf;
    document.getElementById('dashTone').textContent = overview.overall_tone || '—';

    const watchBtn = document.getElementById('dashWatchBtn');
    if (watchBtn) watchBtn.href = meta.video_url || '#';

    // 2. Metrics Strip (honest empty states — never fabricate 88/100 or Positive)
    document.getElementById('metricDuration').textContent = meta.duration || metrics.duration || '--:--';
    document.getElementById('metricTopics').textContent = (data.topics || []).length || metrics.topics_count || '0';
    document.getElementById('metricChapters').textContent = (data.chapters || []).length || metrics.chapters_count || '0';
    document.getElementById('metricKeyPoints').textContent = (data.key_takeaways || []).length || metrics.key_points_count || '0';

    let qualityDisplay = 'N/A';
    if (typeof data.quality_scorecard?.overall_score === 'number') {
        qualityDisplay = `${Math.round(data.quality_scorecard.overall_score)}/100`;
    } else if (typeof metrics.quality_score === 'number') {
        const scaled = metrics.quality_score <= 10 ? Math.round(metrics.quality_score * 10) : Math.round(metrics.quality_score);
        qualityDisplay = `${scaled}/100`;
    }
    document.getElementById('metricQuality').textContent = qualityDisplay;
    document.getElementById('metricSentiment').textContent = overview.sentiment_label || metrics.sentiment || 'N/A';

    // 3. Render Mode 1: UNDERSTAND
    const sumEl = document.getElementById('overviewSummaryText');
    if (sumEl) {
        sumEl.innerHTML = overview.summary
            ? formatRichMarkdown(overview.summary)
            : '<p class="text-muted">Executive summary unavailable for this analysis.</p>';
    }
    renderSummaryEvidence(overview.evidence_links || [], data._verification?.summary_verification || null);
    renderQualityScorecard(data.quality_scorecard);
    renderEngagementCurve(data.engagement_curve || [], meta.duration_seconds || 1800);
    renderTakeaways(data.key_takeaways || []);
    renderMultiTrackTimeline(data);
    renderChapters(data.chapters || []);
    renderVideoMap(data.knowledge_graph || {});
    renderVisualMoments(data.visual_moments || [], meta.video_id);
    renderTranscript(data._transcript_sample || []);
    copilotChatHistory = [];
    renderCopilotPrecomputed(data.copilot_briefing);

    // 4. Render Mode 2: RESEARCH (both primary Research pane and secondary drawer containers)
    renderClaims(data.claims || []);
    renderEntities(data.entities || {});
    renderRepetitions(data.repetitions || []);
    renderContradictions(data.contradictions || []);
    renderSpeakers(data.speakers || []);
    renderQuotes(data.quotes || []);

    // 5. Render Mode 3: LEARN (both primary Learn pane and secondary drawer containers)
    renderDefinitions(data.learning?.key_definitions || []);
    renderStudyNotes(data.learning?.study_notes || []);
    setupFlashcards(data.learning?.flashcards || []);
    setupQuiz(data.learning?.quiz || []);

    // 6. Render Mode 4: CREATE / ACT
    renderViralClips(data.creator_repurposing?.viral_clips || []);
    renderSocialPosts(data.creator_repurposing?.social_posts || {}, data.creator_repurposing?.youtube_chapters_raw || '');

    // 7. Update Compare current video label
    const compareCur = document.getElementById('compareCurrentVideoName');
    if (compareCur) compareCur.textContent = meta.title || 'Current Video';

    // 8. Content-Type Adaptive Layout
    const cType = (overview.content_type || '').toLowerCase();
    if (cType.includes('lecture') || cType.includes('tutorial') || cType.includes('course')) {
        switchMainMode('learn');
        showToast('📚 Content detected as ' + overview.content_type + ' — Switched to Learn Mode');
    } else {
        switchMainMode('understand');
    }
}

function _buildVerificationPillHtml(item) {
    if (!item || typeof item !== 'object') return '';
    const status = (item.grounding_status || '').toUpperCase();
    if (status === 'VERIFIED' || (item.verified === true && !item.flagged && !status)) {
        return '<span class="verify-badge verify-verified">✓ VERIFIED</span>';
    }
    if (status === 'UNVERIFIED_NO_TRANSCRIPT') {
        return '<span class="verify-badge verify-unverified">⚠ UNVERIFIED (No Transcript)</span>';
    }
    if (status === 'PARTIAL_EVIDENCE') {
        return '<span class="verify-badge verify-partial">⚠ PARTIAL EVIDENCE</span>';
    }
    if (status === 'UNGROUNDED' || item.verified === false || item.flagged === true) {
        return '<span class="verify-badge verify-ungrounded">⚠ UNGROUNDED</span>';
    }
    return '<span class="verify-badge verify-neutral">○ UNVERIFIED</span>';
}

function renderSummaryEvidence(evidenceLinks, summaryStats) {
    const container = document.getElementById('summaryEvidenceContainer');
    const badge = document.getElementById('summaryGroundingBadge');
    const links = Array.isArray(evidenceLinks) ? evidenceLinks : [];
    window._currentSummaryEvidence = links;

    if (badge) {
        if (summaryStats && typeof summaryStats.verified_count === 'number' && typeof summaryStats.total_sentences === 'number' && summaryStats.total_sentences > 0) {
            badge.textContent = `${summaryStats.verified_count}/${summaryStats.total_sentences} Sentences Verified`;
        } else if (links.length > 0) {
            const verifiedCount = links.filter(l => l.verified === true || l.grounding_status === 'VERIFIED').length;
            badge.textContent = `${verifiedCount}/${links.length} Sentences Verified`;
        } else {
            badge.textContent = 'High-Level Synthesis';
        }
    }

    if (!container) return;
    if (!links.length) {
        container.style.display = 'none';
        container.innerHTML = '';
        return;
    }

    container.style.display = 'block';
    container.innerHTML = `
        <div class="summary-evidence-header">
            <span>🔍 Executive Summary Sentence Verification (${links.length})</span>
        </div>
        <div class="summary-evidence-list">
            ${links.map((ev, idx) => {
                const sec = ev.seconds !== undefined ? ev.seconds : parseTimestampToSeconds(ev.timestamp);
                const ts = ev.timestamp || (ev.seconds !== undefined ? formatSeconds(ev.seconds) : 'N/A');
                const excerpt = ev.transcript_excerpt || ev.source_excerpt || '';
                const stmt = ev.statement || ev.claim || ev.text || '';
                return `
                    <div class="summary-evidence-row ${ev.flagged ? 'flagged' : ''}">
                        <div class="summary-evidence-top">
                            ${_buildVerificationPillHtml(ev)}
                            ${ts !== 'N/A'
                                ? `<button class="timestamp-pill" onclick="jumpToSecond(${sec})"><span>▶</span> ${escapeHtml(ts)}</button>`
                                : `<span class="text-muted font-sm">No timestamp</span>`}
                            <button class="btn-hero btn-secondary-hero btn-sm" onclick="openSummaryEvidenceInspector(${idx})">🔍 Inspect</button>
                        </div>
                        <div class="summary-evidence-stmt">${escapeHtml(stmt)}</div>
                        ${excerpt ? `<div class="summary-evidence-excerpt">Transcript: "${escapeHtml(excerpt)}"</div>` : '<div class="summary-evidence-excerpt text-muted">No matching transcript excerpt found.</div>'}
                    </div>
                `;
            }).join('')}
        </div>
    `;
}

function openSummaryEvidenceInspector(idx) {
    const item = (window._currentSummaryEvidence || [])[idx];
    if (!item) return;
    openEvidenceInspector({
        statement: item.statement || item.claim || item.text || '',
        transcript_excerpt: item.transcript_excerpt || item.source_excerpt || '',
        timestamp: item.timestamp || 'N/A',
        seconds: item.seconds,
        confidence_score: item.confidence_score,
        verified: item.verified,
        flagged: item.flagged,
        grounding_status: item.grounding_status,
        speaker: item.speaker,
        speaker_verified: item.speaker_verified,
        tier: 'Executive Summary Sentence',
        explanation: item.verification_note || ''
    });
}

// ===== Mode 1: Quality Scorecard & Engagement Curve =====
function renderQualityScorecard(scorecard) {
    const badge = document.getElementById('scorecardOverallBadge');
    const container = document.getElementById('scorecardBars');
    const strengthsEl = document.getElementById('scorecardStrengths');
    const weakEl = document.getElementById('scorecardWeaknesses');

    if (!scorecard || typeof scorecard.overall_score !== 'number') {
        if (badge) badge.textContent = 'Overall: N/A';
        if (container) container.innerHTML = '<p class="text-muted">Quality scorecard unavailable for this analysis.</p>';
        if (strengthsEl) strengthsEl.innerHTML = '<li class="text-muted">Unavailable</li>';
        if (weakEl) weakEl.innerHTML = '<li class="text-muted">Unavailable</li>';
        return;
    }

    if (badge) badge.textContent = `Overall: ${Math.round(scorecard.overall_score)}/100`;

    const metrics = [
        { label: "Information Density", score: scorecard.density_score },
        { label: "Clarity & Articulation", score: scorecard.clarity_score },
        { label: "Narrative Structure", score: scorecard.structure_score },
        { label: "Audience Engagement", score: scorecard.engagement_score },
        { label: "Conceptual Depth", score: scorecard.depth_score },
        { label: "Pacing & Flow", score: scorecard.pacing_score }
    ];

    if (container) {
        container.innerHTML = metrics.map(m => {
            const hasScore = typeof m.score === 'number' && !isNaN(m.score);
            const val = hasScore ? Math.max(0, Math.min(100, Math.round(m.score))) : 0;
            return `
                <div class="scorecard-bar-row">
                    <div class="scorecard-bar-meta">
                        <span>${m.label}</span>
                        <strong>${hasScore ? `${val}/100` : 'N/A'}</strong>
                    </div>
                    <div class="scorecard-bar-track">
                        <div class="scorecard-bar-fill" style="width: ${val}%;"></div>
                    </div>
                </div>
            `;
        }).join('');
    }

    if (strengthsEl) {
        const sList = Array.isArray(scorecard.strengths) ? scorecard.strengths : [];
        strengthsEl.innerHTML = sList.length
            ? sList.map(s => `<li>${escapeHtml(s)}</li>`).join('')
            : '<li class="text-muted">None listed</li>';
    }

    if (weakEl) {
        const wList = Array.isArray(scorecard.weaknesses) ? scorecard.weaknesses : [];
        weakEl.innerHTML = wList.length
            ? wList.map(w => `<li>${escapeHtml(w)}</li>`).join('')
            : '<li class="text-muted">None listed</li>';
    }
}

function renderEngagementCurve(points, totalSec) {
    const svg = document.getElementById('engagementSvg');
    const peakCard = document.getElementById('peakMomentCard');
    const peakText = document.getElementById('peakMomentText');

    if (!svg) return;
    if (!points || !points.length) {
        svg.innerHTML = '<text x="250" y="80" fill="#71717A" text-anchor="middle" font-size="13">Engagement curve unavailable.</text>';
        svg.onclick = null;
        if (peakText) peakText.textContent = 'Engagement curve unavailable.';
        if (peakCard) {
            peakCard.onclick = null;
            peakCard.title = '';
        }
        return;
    }

    const width = 500;
    const height = 140;
    const padding = 20;

    let peakPoint = points[0];
    points.forEach(p => {
        if ((p.score || 0) > (peakPoint?.score || 0)) peakPoint = p;
    });

    if (peakText && peakPoint) {
        const pScore = typeof peakPoint.score === 'number' ? ` (Score: ${peakPoint.score}/100)` : '';
        peakText.innerHTML = `<span style="color:var(--text-primary); font-weight:700;">★ ${escapeHtml(peakPoint.time || '—')}</span> — <strong>${escapeHtml(peakPoint.highlight || 'Turning point')}</strong>${pScore}`;
        if (peakCard) {
            const peakSec = parseTimestampToSeconds(peakPoint.time);
            peakCard.onclick = () => jumpToSecond(peakSec);
            peakCard.title = "Click to jump to peak moment on YouTube";
        }
    }

    const maxScore = 100;
    const minScore = 40;

    const coords = points.map((p, idx) => {
        const x = padding + (idx / Math.max(1, points.length - 1)) * (width - 2 * padding);
        const rawScore = Number.isFinite(Number(p.score)) ? Number(p.score) : minScore;
        const normScore = Math.max(0, Math.min(1, (rawScore - minScore) / (maxScore - minScore)));
        const y = height - padding - normScore * (height - 2 * padding);
        return { x, y, point: p };
    });

    let pathD = `M ${coords[0].x} ${coords[0].y}`;
    for (let i = 1; i < coords.length; i++) {
        const prev = coords[i - 1];
        const cur = coords[i];
        const cpX = (prev.x + cur.x) / 2;
        pathD += ` C ${cpX} ${prev.y}, ${cpX} ${cur.y}, ${cur.x} ${cur.y}`;
    }

    let areaD = `${pathD} L ${coords[coords.length - 1].x} ${height - 6} L ${coords[0].x} ${height - 6} Z`;

    let svgHtml = `
        <defs>
            <linearGradient id="engGrad" x1="0%" y1="0%" x2="0%" y2="100%">
                <stop offset="0%" stop-color="#FFFFFF" stop-opacity="0.12"/>
                <stop offset="100%" stop-color="#FFFFFF" stop-opacity="0.0"/>
            </linearGradient>
        </defs>
        <rect width="100%" height="100%" fill="transparent" style="cursor: crosshair;"/>
        <path d="${areaD}" fill="url(#engGrad)" style="cursor: pointer;"/>
        <path d="${pathD}" fill="none" stroke="#E4E4E7" stroke-width="2" stroke-linecap="round"/>
    `;

    coords.forEach(c => {
        const isPeak = c.point === peakPoint;
        const color = isPeak ? '#FFFFFF' : '#71717A';
        const r = isPeak ? 5.5 : 3.5;
        const sec = parseTimestampToSeconds(c.point.time);
        svgHtml += `
            <g class="eng-point" style="cursor: pointer;" onclick="event.stopPropagation(); jumpToSecond(${sec})" title="${escapeHtml(c.point.time)}: ${escapeHtml(c.point.highlight || '')} (${c.point.score !== undefined ? c.point.score + '/100' : 'N/A'}) — Click to seek">
                <circle cx="${c.x}" cy="${c.y}" r="${r + 5}" fill="transparent"/>
                <circle cx="${c.x}" cy="${c.y}" r="${r}" fill="${color}" stroke="#0C0C0D" stroke-width="2"/>
                <text x="${c.x}" y="${height - 4}" font-size="9" fill="#71717A" text-anchor="middle">${escapeHtml(c.point.time)}</text>
            </g>
        `;
    });

    svg.innerHTML = svgHtml;

    svg.onclick = (e) => {
        const rect = svg.getBoundingClientRect();
        const clickX = e.clientX - rect.left;
        const ratio = Math.max(0, Math.min(1, (clickX - padding) / (rect.width - 2 * padding)));
        const targetSec = Math.round(ratio * (totalSec || 1800));
        jumpToSecond(targetSec);
    };
}

// ===== Mode 1: Key Strategic Takeaways =====
function renderTakeaways(takeaways) {
    const grid = document.getElementById('takeawaysGrid');
    if (!grid) return;

    window._currentTakeaways = Array.isArray(takeaways) ? takeaways : [];
    if (!window._currentTakeaways.length) {
        grid.innerHTML = '<p class="text-muted">No key takeaways available for this analysis.</p>';
        return;
    }

    grid.innerHTML = window._currentTakeaways.map((t, idx) => {
        const imp = (t.importance || 'HIGH').toUpperCase();
        const badgeClass = imp === 'CRITICAL' ? 'importance-critical' : imp === 'HIGH' ? 'importance-high' : 'importance-medium';
        const seconds = t.seconds !== undefined ? t.seconds : parseTimestampToSeconds(t.timestamp);
        const verifyPill = _buildVerificationPillHtml(t);
        return `
            <div class="takeaway-card">
                <div>
                    <div class="takeaway-top-bar">
                        <span class="takeaway-id">${escapeHtml(t.id || ('#' + (idx + 1)))}</span>
                        <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;">
                            ${verifyPill}
                            <span class="importance-pill ${badgeClass}">● ${imp}</span>
                        </div>
                    </div>
                    <h4 class="takeaway-title">${formatInlineMarkdown(t.title || t.point || t.takeaway || '')}</h4>
                    <p class="takeaway-desc">${formatInlineMarkdown(t.description || '')}</p>
                </div>
                <div class="takeaway-footer">
                    <button class="timestamp-pill" onclick="jumpToSecond(${seconds})">
                        <span>▶</span> ${escapeHtml(t.timestamp || '00:00')}
                    </button>
                    <button class="btn-hero btn-secondary-hero btn-sm confidence-clickable-badge" onclick="openTakeawayInspector(${idx}); event.stopPropagation();" title="Inspect Grounded Evidence">
                        🔍 Inspect
                    </button>
                    <button class="btn-hero btn-secondary-hero btn-sm" onclick="askCopilot('Deeply analyze and provide supporting evidence for takeaway: ${escapeJsString(t.title || t.point || '')}')">
                        Ask Copilot ✦
                    </button>
                    <span class="confidence-tag">${escapeHtml(t.confidence || t.grounding_status || 'N/A')}</span>
                </div>
            </div>
        `;
    }).join('');
}

function openTakeawayInspector(idx) {
    const t = (window._currentTakeaways || [])[idx];
    if (!t) return;
    openEvidenceInspector({
        statement: t.title || t.point || t.takeaway || '',
        transcript_excerpt: t.transcript_excerpt || t.source_excerpt || '',
        timestamp: t.timestamp || '00:00',
        seconds: t.seconds,
        confidence_score: t.confidence_score ?? null,
        verified: t.verified,
        flagged: t.flagged,
        grounding_status: t.grounding_status,
        speaker: t.speaker,
        speaker_verified: t.speaker_verified,
        tier: 'Executive Takeaway',
        explanation: t.verification_note || t.description || ''
    });
}

// ===== Mode 1: Multi-Track Layered Timeline =====
function renderMultiTrackTimeline(data) {
    const meta = data._meta || {};
    const totalSec = meta.duration_seconds || 1800;

    document.getElementById('timelineStartLabel').textContent = '00:00';
    document.getElementById('timelineEndLabel').textContent = meta.duration || 'Full Video';
    document.getElementById('timelineMidLabel').textContent = formatSeconds(totalSec / 2);

    // Track 1: Topics Track
    const topicsCanvas = document.getElementById('track-topics-canvas');
    if (topicsCanvas) {
        const topics = data.topics || [];
        topicsCanvas.innerHTML = topics.map((t, idx) => {
            const widthPct = t.percentage || (100 / Math.max(1, topics.length));
            const leftPct = (idx * (100 / Math.max(1, topics.length)));
            return `
                <div class="track-pill-item" style="left: ${leftPct}%; width: ${Math.max(15, widthPct - 2)}%;" title="${escapeHtml(t.name)} (${widthPct}%)" onclick="selectTrackMoment('${escapeJsString(t.name)}', 'Topic Focus (${widthPct}% dialogue share)', 0)">
                    ${escapeHtml(t.name)}
                </div>
            `;
        }).join('');
    }

    // Track 2: Speakers Track
    const spCanvas = document.getElementById('track-speakers-canvas');
    if (spCanvas) {
        const speakers = data.speakers || [];
        spCanvas.innerHTML = speakers.map((sp, idx) => {
            const left = idx === 0 ? 0 : 55;
            const w = idx === 0 ? 53 : 45;
            return `
                <div class="track-pill-item" style="left: ${left}%; width: ${w}%; background: rgba(34, 197, 94, 0.18); border-color: rgba(34, 197, 94, 0.4); color: #4ade80;" onclick="selectTrackMoment('${escapeJsString(sp.speaker)}', 'Dialogue Share: ${sp.percentage}%', 0)">
                    🎙️ ${escapeHtml(sp.speaker)}
                </div>
            `;
        }).join('');
    }

    // Track 3: Claims Track
    const claimsCanvas = document.getElementById('track-claims-canvas');
    if (claimsCanvas) {
        const claims = data.claims || [];
        claimsCanvas.innerHTML = claims.map(c => {
            const sec = c.seconds || parseTimestampToSeconds(c.timestamp);
            const leftPct = Math.min(98, Math.max(1, (sec / totalSec) * 100));
            const typeColor = (c.type || '').toLowerCase().includes('fact') ? '#22C55E' : '#F59E0B';
            return `
                <div class="track-marker-dot" style="left: ${leftPct}%; background: ${typeColor};" title="${escapeHtml(c.claim)} [${c.timestamp}]" onclick="selectTrackMoment('${escapeJsString(c.claim)}', 'Claim Type: ${escapeJsString(c.type)}', ${sec}, '${c.timestamp}')"></div>
            `;
        }).join('');
    }

    // Track 4: Scenes Track
    const scenesCanvas = document.getElementById('track-scenes-canvas');
    if (scenesCanvas) {
        const moments = data.visual_moments || [];
        scenesCanvas.innerHTML = moments.map(vm => {
            const sec = vm.seconds || parseTimestampToSeconds(vm.timestamp);
            const leftPct = Math.min(98, Math.max(1, (sec / totalSec) * 100));
            return `
                <div class="track-marker-dot" style="left: ${leftPct}%; background: #8B7CFF;" title="${escapeHtml(vm.title)} (${vm.scene_type}) [${vm.timestamp}]" onclick="selectTrackMoment('${escapeJsString(vm.title)}', '${escapeJsString(vm.takeaway)}', ${sec}, '${vm.timestamp}')"></div>
            `;
        }).join('');
    }
}

function toggleTimelineTrack(trackName) {
    const row = document.getElementById('track-' + trackName + '-row');
    const checkbox = document.getElementById('toggle' + trackName.charAt(0).toUpperCase() + trackName.slice(1));
    if (row && checkbox) {
        row.style.display = checkbox.checked ? 'flex' : 'none';
    }
}

function selectTrackMoment(title, desc, sec, timeStr) {
    currentActiveSecond = sec;
    const timeBadge = document.getElementById('activeMomentTime');
    const titleEl = document.getElementById('activeMomentTitle');
    const descEl = document.getElementById('activeMomentDesc');

    if (timeBadge) timeBadge.textContent = timeStr || formatSeconds(sec);
    if (titleEl) titleEl.textContent = title;
    if (descEl) descEl.textContent = desc;

    const playBtn = document.getElementById('activeMomentPlayBtn');
    if (playBtn) playBtn.textContent = `▶ Play on YouTube from ${timeStr || formatSeconds(sec)}`;
}

function playCurrentMoment() {
    jumpToSecond(currentActiveSecond);
}

// ===== Mode 1: Chapters Breakdown =====
function renderChapters(chapters) {
    const list = document.getElementById('chaptersList');
    if (!list) return;

    const badge = document.getElementById('chaptersCountBadge');
    if (badge) badge.textContent = `${chapters.length} Chapters`;

    if (!chapters.length) {
        list.innerHTML = '<p class="text-muted">No chapters available for this analysis.</p>';
        return;
    }

    list.innerHTML = chapters.map(ch => {
        const startSec = ch.start_seconds || parseTimestampToSeconds(ch.start_time);
        return `
            <div class="chapter-card">
                <div class="chapter-top-line">
                    <div class="chapter-left-meta">
                        <span class="chapter-number">${escapeHtml(ch.number || '01')}</span>
                        <h4 class="chapter-title">${escapeHtml(ch.title)}</h4>
                    </div>
                    <div style="display:flex; gap:8px; align-items:center;">
                        <button class="timestamp-pill" onclick="jumpToSecond(${startSec})">
                            <span>▶</span> ${escapeHtml(ch.start_time || '00:00')} - ${escapeHtml(ch.end_time || '')}
                        </button>
                        <button class="btn-hero btn-secondary-hero btn-sm" onclick="askCopilot('Break down the concepts covered in chapter: ${escapeJsString(ch.title)} at [${escapeJsString(ch.start_time || '00:00')}]')">
                            Ask Copilot ✦
                        </button>
                    </div>
                </div>
                <p class="chapter-summary">${escapeHtml(ch.summary || '')}</p>
                <div class="chapter-bullets">
                    ${(ch.key_points || []).map(pt => `<div class="bullet-point"><span>•</span> ${escapeHtml(pt)}</div>`).join('')}
                </div>
            </div>
        `;
    }).join('');
}

// ===== Mode 1: Video Map / Knowledge Graph =====
function renderVideoMap(kg) {
    const svg = document.getElementById('videoMapSvg');
    if (!svg) return;

    const nodes = kg.nodes || [];
    const links = kg.links || [];

    if (!nodes.length) {
        svg.innerHTML = '<text x="350" y="175" fill="#71717A" text-anchor="middle" font-size="14">No concept graph generated</text>';
        return;
    }

    const width = 700;
    const height = 350;
    const cx = width / 2;
    const cy = height / 2;

    // Distribute nodes in a radial constellation layout
    const nodeCoords = {};
    nodes.forEach((n, idx) => {
        if (idx === 0) {
            nodeCoords[n.id] = { x: cx, y: cy, node: n };
        } else {
            const angle = ((idx - 1) / (nodes.length - 1)) * 2 * Math.PI;
            const radius = 125 + (idx % 2 === 0 ? 25 : -25);
            nodeCoords[n.id] = {
                x: cx + Math.cos(angle) * radius,
                y: cy + Math.sin(angle) * radius,
                node: n
            };
        }
    });

    let linksHtml = '';
    links.forEach((l, idx) => {
        const s = nodeCoords[l.source];
        const t = nodeCoords[l.target];
        if (s && t) {
            linksHtml += `
                <line id="kg-link-${idx}" data-source="${escapeHtml(l.source)}" data-target="${escapeHtml(l.target)}" x1="${s.x}" y1="${s.y}" x2="${t.x}" y2="${t.y}" stroke="rgba(255, 255, 255, 0.12)" stroke-width="1.5" class="kg-link" style="transition: opacity 0.25s, stroke 0.25s;"/>
            `;
        }
    });

    let nodesHtml = '';
    Object.values(nodeCoords).forEach((c, idx) => {
        const isCenter = idx === 0;
        const r = isCenter ? 24 : 18;
        const color = isCenter ? '#FFFFFF' : (c.node.type === 'entity' ? '#D4D4D8' : (c.node.type === 'theme' ? '#A1A1AA' : '#71717A'));
        const safeId = String(c.node.id).replace(/[^a-zA-Z0-9_-]/g, '_');
        nodesHtml += `
            <g id="kg-node-${safeId}" class="kg-node" data-id="${escapeHtml(c.node.id)}" onclick="selectConceptNode('${escapeJsString(c.node.id)}')" style="cursor: pointer; transition: opacity 0.25s, transform 0.25s;">
                <circle cx="${c.x}" cy="${c.y}" r="${r + 6}" fill="none" stroke="transparent" stroke-width="2.5" class="kg-node-ring" id="kg-ring-${safeId}"/>
                <circle cx="${c.x}" cy="${c.y}" r="${r}" fill="${color}" stroke="#0C0C0D" stroke-width="2.5" class="kg-node-circle"/>
                <text x="${c.x}" y="${c.y + r + 14}" class="kg-node-label" text-anchor="middle" fill="#E4E4E7" font-size="11" font-weight="600">${escapeHtml(c.node.label)}</text>
            </g>
        `;
    });

    svg.innerHTML = `
        <rect width="100%" height="100%" fill="transparent" onclick="deselectConceptNode()"/>
        <g id="kg-links-group">${linksHtml}</g>
        <g id="kg-nodes-group">${nodesHtml}</g>
    `;
}

function selectConceptNode(nodeId) {
    if (!currentAnalysis || !currentAnalysis.knowledge_graph) return;
    const kg = currentAnalysis.knowledge_graph;
    const nodes = kg.nodes || [];
    const links = kg.links || [];
    const node = nodes.find(n => n.id === nodeId);
    if (!node) return;

    selectedConceptId = nodeId;

    // Find connected node IDs
    const connectedNodeIds = new Set([nodeId]);
    links.forEach(l => {
        if (l.source === nodeId) connectedNodeIds.add(l.target);
        if (l.target === nodeId) connectedNodeIds.add(l.source);
    });

    // Dim unrelated nodes to 0.22 opacity, highlight selected & connected
    nodes.forEach(n => {
        const safeId = String(n.id).replace(/[^a-zA-Z0-9_-]/g, '_');
        const el = document.getElementById(`kg-node-${safeId}`);
        const ring = document.getElementById(`kg-ring-${safeId}`);
        if (el) {
            if (n.id === nodeId) {
                el.style.opacity = '1';
                if (ring) {
                    ring.setAttribute('stroke', '#8B7CFF');
                    ring.setAttribute('stroke-width', '2.5');
                }
            } else if (connectedNodeIds.has(n.id)) {
                el.style.opacity = '0.95';
                if (ring) {
                    ring.setAttribute('stroke', 'rgba(139, 124, 255, 0.45)');
                    ring.setAttribute('stroke-width', '1.5');
                }
            } else {
                el.style.opacity = '0.22';
                if (ring) ring.setAttribute('stroke', 'transparent');
            }
        }
    });

    // Dim unrelated links to 0.12 opacity
    const linkEls = document.querySelectorAll('.kg-link');
    linkEls.forEach(linkEl => {
        const s = linkEl.getAttribute('data-source');
        const t = linkEl.getAttribute('data-target');
        if (s === nodeId || t === nodeId) {
            linkEl.style.opacity = '1';
            linkEl.setAttribute('stroke', '#8B7CFF');
            linkEl.setAttribute('stroke-width', '2.5');
        } else {
            linkEl.style.opacity = '0.12';
            linkEl.setAttribute('stroke', 'rgba(255, 255, 255, 0.06)');
            linkEl.setAttribute('stroke-width', '1');
        }
    });

    const box = document.getElementById('conceptDetailBox');
    const titleEl = document.getElementById('selectedConceptTitle');
    const countEl = document.getElementById('selectedConceptCount');
    const stampsEl = document.getElementById('conceptTimestampsRow');

    if (box && titleEl && countEl && stampsEl) {
        box.style.display = 'block';
        titleEl.textContent = node.label;
        const occText = (node.occurrences !== undefined && node.occurrences !== null)
            ? ` • Mentioned ${node.occurrences} times`
            : '';
        countEl.textContent = `Type: ${node.type || 'concept'}${occText}`;

        const times = Array.isArray(node.timestamps) && node.timestamps.length
            ? node.timestamps
            : (node.timestamp ? [node.timestamp] : []);
        stampsEl.innerHTML = times.length
            ? times.map(t => {
                const sec = parseTimestampToSeconds(t);
                return `
                    <button class="timestamp-pill" onclick="jumpToSecond(${sec})">
                        <span>▶</span> ${escapeHtml(t)} ↗
                    </button>
                `;
            }).join('')
            : '<span class="text-muted font-sm">No timestamps available</span>';
    }
}

function deselectConceptNode() {
    selectedConceptId = null;
    const kg = currentAnalysis?.knowledge_graph;
    if (!kg) return;
    (kg.nodes || []).forEach(n => {
        const safeId = String(n.id).replace(/[^a-zA-Z0-9_-]/g, '_');
        const el = document.getElementById(`kg-node-${safeId}`);
        const ring = document.getElementById(`kg-ring-${safeId}`);
        if (el) el.style.opacity = '1';
        if (ring) ring.setAttribute('stroke', 'transparent');
    });
    document.querySelectorAll('.kg-link').forEach(linkEl => {
        linkEl.style.opacity = '1';
        linkEl.setAttribute('stroke', 'rgba(255, 255, 255, 0.12)');
        linkEl.setAttribute('stroke-width', '1.5');
    });

    const box = document.getElementById('conceptDetailBox');
    if (box) box.style.display = 'none';
}

// ===== Mode 1: Visual & Scene Moments =====
function renderVisualMoments(moments, videoId) {
    const grid = document.getElementById('visualMomentsGrid');
    if (!grid) return;

    if (!moments.length) {
        grid.innerHTML = '<p class="text-muted">No visual slide or screen moments detected.</p>';
        return;
    }

    grid.innerHTML = moments.map((vm, idx) => {
        const sec = vm.seconds || parseTimestampToSeconds(vm.timestamp);
        const thumbNum = (idx % 3) + 1;
        const imgUrl = `https://img.youtube.com/vi/${videoId}/${thumbNum}.jpg`;

        return `
            <div class="visual-moment-card">
                <div class="visual-thumb-wrapper" onclick="jumpToSecond(${sec})">
                    <img src="${imgUrl}" alt="${escapeHtml(vm.title)}" onerror="this.src='https://img.youtube.com/vi/${videoId}/hqdefault.jpg'">
                    <span class="scene-type-badge">${escapeHtml(vm.scene_type || 'Scene')}</span>
                </div>
                <div class="visual-meta">
                    <div>
                        <div class="visual-title">${escapeHtml(vm.title)}</div>
                        ${vm.ocr_text ? `<div class="visual-ocr">OCR: ${escapeHtml(vm.ocr_text)}</div>` : ''}
                        <div class="visual-takeaway">${escapeHtml(vm.takeaway)}</div>
                    </div>
                    <div class="takeaway-footer mt-12">
                        <button class="timestamp-pill" onclick="jumpToSecond(${sec})">
                            <span>▶</span> ${escapeHtml(vm.timestamp || '00:00')}
                        </button>
                        <button class="btn-hero btn-secondary-hero btn-sm" onclick="askCopilot('Deeply analyze the visual shown at ${vm.timestamp}: ${escapeJsString(vm.title)}')">
                            Analyze ✦
                        </button>
                    </div>
                </div>
            </div>
        `;
    }).join('');
}

// ===== Mode 1: Split-Screen Transcript & Search Highlighting =====
let rawTranscriptSnippets = [];

function renderTranscript(snippets) {
    rawTranscriptSnippets = snippets || [];
    const scrollArea = document.getElementById('transcriptScrollArea');
    if (!scrollArea) return;

    if (!rawTranscriptSnippets.length) {
        scrollArea.innerHTML = '<p class="text-muted" style="padding:16px;">Transcript unavailable for this video.</p>';
        return;
    }

    scrollArea.innerHTML = rawTranscriptSnippets.map((s, idx) => `
        <div class="transcript-line-card" onclick="selectTranscriptLine(${idx})" id="tline-${idx}" data-text="${escapeHtml((s.text || '').toLowerCase())}">
            <span class="line-time">${escapeHtml(s.timestamp || '00:00')}</span>
            <span class="line-text" id="tline-text-${idx}">${escapeHtml(s.text || '')}</span>
        </div>
    `).join('');
}

function filterTranscript(keyword) {
    const val = (keyword || '').toLowerCase().trim();
    rawTranscriptSnippets.forEach((s, idx) => {
        const card = document.getElementById(`tline-${idx}`);
        const textSpan = document.getElementById(`tline-text-${idx}`);
        if (!card || !textSpan) return;

        if (!val) {
            card.style.display = 'flex';
            textSpan.innerHTML = escapeHtml(s.text);
            return;
        }

        const lower = s.text.toLowerCase();
        if (lower.includes(val)) {
            card.style.display = 'flex';
            // Highlight matching occurrence
            const reg = new RegExp(`(${escapeRegex(val)})`, 'gi');
            textSpan.innerHTML = escapeHtml(s.text).replace(reg, '<mark class="transcript-match">$1</mark>');
        } else {
            card.style.display = 'none';
        }
    });
}

function selectTranscriptLine(idx) {
    if (!currentAnalysis || !currentAnalysis._transcript_sample) return;
    const item = currentAnalysis._transcript_sample[idx];
    if (!item) return;

    document.querySelectorAll('.transcript-line-card').forEach((card, i) => {
        card.classList.toggle('active', i === idx);
    });

    const body = document.getElementById('contextInsightBody');
    if (body) {
        body.innerHTML = `
            <div class="active-context-card">
                <span class="moment-badge">${item.timestamp}</span>
                <p class="mt-12"><strong>Spoken Statement:</strong></p>
                <p class="transcript-quote">"${escapeHtml(item.text)}"</p>
                <div class="mt-16 flex-row-gap">
                    <button class="btn-hero btn-primary-hero btn-sm" onclick="jumpToSecond(${item.start})">
                        ▶ Jump to ${item.timestamp} on YouTube
                    </button>
                    <button class="btn-hero btn-secondary-hero btn-sm" onclick="askCopilot('Analyze this statement spoken at ${item.timestamp}: &quot;${escapeJsString(item.text)}&quot;')">
                        Ask Copilot ✦
                    </button>
                </div>
            </div>
        `;
    }
}

// ===== Mode 2: RESEARCH MODE =====
function _renderClaimsMarkup(claims) {
    const iconMap = {
        'fact': '✓',
        'opinion': '💬',
        'prediction': '🔮',
        'statistic': '📊',
        'speculation': '❓'
    };
    return claims.map((c, idx) => {
        const typeKey = (c.type || 'Fact').toLowerCase();
        const icon = iconMap[typeKey] || '🔍';
        const sec = c.seconds !== undefined ? c.seconds : parseTimestampToSeconds(c.timestamp);
        const verifyPill = _buildVerificationPillHtml(c);
        const excerpt = c.transcript_excerpt || c.source_excerpt || '';
        return `
            <div class="claim-row" data-type="${typeKey}" onclick="selectClaim('${escapeJsString(c.claim || '')}', ${sec})">
                <span class="claim-type-icon">${icon}</span>
                <div class="claim-content">
                    <div class="claim-text">${formatInlineMarkdown(c.claim || '')}</div>
                    ${c.context ? `<div class="claim-context">${formatInlineMarkdown(c.context)}</div>` : ''}
                    ${excerpt ? `<div class="claim-context text-muted mt-4"><em>Transcript excerpt:</em> "${escapeHtml(excerpt)}"</div>` : ''}
                    ${c.verification_note ? `<div class="claim-context text-muted mt-4"><em>Verification:</em> ${formatInlineMarkdown(c.verification_note)}</div>` : ''}
                </div>
                <div style="display:flex; flex-direction:column; align-items:flex-end; gap:6px; flex-shrink:0;">
                    <div style="display:flex; gap:6px; align-items:center; flex-wrap:wrap; justify-content:flex-end;">
                        ${verifyPill}
                        <button class="timestamp-pill" onclick="jumpToSecond(${sec}); event.stopPropagation();">
                            <span>▶</span> ${escapeHtml(c.timestamp || '00:00')}
                        </button>
                        <button class="btn-hero btn-secondary-hero btn-sm confidence-clickable-badge" onclick="openClaimInspector(${idx}); event.stopPropagation();" title="Inspect Grounded Evidence">
                            🔍 Inspect
                        </button>
                        <button class="btn-hero btn-secondary-hero btn-sm" onclick="askCopilot('What is the context and evidence for claim: ${escapeJsString(c.claim || '')}?'); event.stopPropagation();">
                            Ask Copilot ✦
                        </button>
                    </div>
                    <span class="confidence-tag">${escapeHtml(c.confidence || c.grounding_status || 'Unverified')}</span>
                </div>
            </div>
        `;
    }).join('');
}

function openClaimInspector(idx) {
    const c = (window._currentClaims || [])[idx];
    if (!c) return;
    openEvidenceInspector({
        statement: c.claim || '',
        transcript_excerpt: c.transcript_excerpt || c.source_excerpt || '',
        timestamp: c.timestamp || '00:00',
        seconds: c.seconds,
        confidence_score: c.confidence_score ?? null,
        verified: c.verified,
        flagged: c.flagged,
        grounding_status: c.grounding_status,
        speaker: c.speaker,
        speaker_verified: c.speaker_verified,
        tier: c.type || 'Fact',
        explanation: c.verification_note || c.context || ''
    });
}

function renderClaims(claims) {
    const list = document.getElementById('claimsList');
    const primaryList = document.getElementById('primaryResearchClaimsList');
    const items = Array.isArray(claims) ? claims : [];
    window._currentClaims = items;

    const totalBadge = document.getElementById('claimsTotalBadge');
    if (totalBadge) totalBadge.textContent = items.length;
    const primaryTotalBadge = document.getElementById('primaryClaimsTotalBadge');
    if (primaryTotalBadge) primaryTotalBadge.textContent = items.length;
    const primaryClaimsBadge = document.getElementById('primaryResearchClaimsBadge');
    if (primaryClaimsBadge) primaryClaimsBadge.textContent = `${items.length} Claims`;

    const html = items.length
        ? _renderClaimsMarkup(items)
        : '<p class="text-muted">No claims extracted for this analysis.</p>';

    if (list) list.innerHTML = html;
    if (primaryList) primaryList.innerHTML = html;
}

function filterClaims(filterType) {
    document.querySelectorAll('.claim-filter-btn').forEach(btn => {
        btn.classList.toggle('active', btn.textContent.toLowerCase().includes(filterType));
    });

    document.querySelectorAll('#claimsList .claim-row, #primaryResearchClaimsList .claim-row').forEach(row => {
        if (filterType === 'all') {
            row.style.display = 'flex';
        } else {
            row.style.display = (row.getAttribute('data-type') || '').includes(filterType) ? 'flex' : 'none';
        }
    });
}

function selectClaim(claimText, timestampSeconds) {
    jumpToSecond(timestampSeconds);
}

function renderEntities(entities) {
    const pList = document.getElementById('entitiesPeopleList');
    const cList = document.getElementById('entitiesCompaniesList');
    const tList = document.getElementById('entitiesToolsList');
    const primaryGrid = document.getElementById('primaryResearchEntitiesGrid');

    const people = entities.people || [];
    const companies = entities.companies || [];
    const tools = entities.tools_software || [];

    const peopleHtml = people.length ? people.map(p => `
        <div class="entity-item-card">
            <div class="entity-name">${escapeHtml(p.name)}</div>
            <div class="entity-context">${escapeHtml(p.role || p.context || '')}</div>
        </div>
    `).join('') : '<div class="text-muted font-sm">No specific individuals identified</div>';

    const companiesHtml = companies.length ? companies.map(c => `
        <div class="entity-item-card">
            <div class="entity-name">${escapeHtml(c.name)}</div>
            <div class="entity-context">${escapeHtml(c.industry || c.context || '')}</div>
        </div>
    `).join('') : '<div class="text-muted font-sm">No corporations mentioned</div>';

    const toolsHtml = tools.length ? tools.map(t => `
        <div class="entity-item-card">
            <div class="entity-name">${escapeHtml(t.name)}</div>
            <div class="entity-context">${escapeHtml(t.category || t.context || '')}</div>
        </div>
    `).join('') : '<div class="text-muted font-sm">No specific software or books detected</div>';

    if (pList) pList.innerHTML = peopleHtml;
    if (cList) cList.innerHTML = companiesHtml;
    if (tList) tList.innerHTML = toolsHtml;

    if (primaryGrid) {
        primaryGrid.innerHTML = `
            <div class="entity-col"><h4>👤 People Mentioned</h4><div class="entity-items-list">${peopleHtml}</div></div>
            <div class="entity-col"><h4>🏢 Companies &amp; Organizations</h4><div class="entity-items-list">${companiesHtml}</div></div>
            <div class="entity-col"><h4>🛠️ Tools, Software &amp; Books</h4><div class="entity-items-list">${toolsHtml}</div></div>
        `;
    }
}

function renderRepetitions(repetitions) {
    const list = document.getElementById('repetitionsList');
    if (!list) return;

    if (!repetitions.length) {
        list.innerHTML = '<p class="text-muted">No redundant or heavily repeated talking points identified.</p>';
        return;
    }

    list.innerHTML = repetitions.map(r => `
        <div class="repetition-card">
            <div class="repetition-header">
                <strong>"${escapeHtml(r.idea)}"</strong>
                <span class="pill-tag">Mentioned ${r.occurrences_count || r.timestamps?.length || 1} times</span>
            </div>
            <p class="text-muted font-sm">${escapeHtml(r.context || '')}</p>
            <div class="mt-8 flex-row-gap">
                ${(r.timestamps || []).map(t => {
                    const sec = parseTimestampToSeconds(t);
                    return `<button class="timestamp-pill" onclick="jumpToSecond(${sec})"><span>▶</span> ${escapeHtml(t)}</button>`;
                }).join(' ')}
            </div>
        </div>
    `).join('');
}

function renderContradictions(contradictions) {
    const list = document.getElementById('contradictionsList');
    const primaryList = document.getElementById('primaryResearchContradictionsList');
    const items = Array.isArray(contradictions) ? contradictions : [];

    const html = !items.length
        ? '<p class="text-muted">No noticeable logical contradictions or conflicting assertions detected.</p>'
        : items.map(c => {
            const secA = c.statement_a?.seconds !== undefined ? c.statement_a.seconds : parseTimestampToSeconds(c.statement_a?.timestamp);
            const secB = c.statement_b?.seconds !== undefined ? c.statement_b.seconds : parseTimestampToSeconds(c.statement_b?.timestamp);
            const topVerify = _buildVerificationPillHtml(c);
            const verifyA = c.statement_a ? _buildVerificationPillHtml(c.statement_a) : '';
            const verifyB = c.statement_b ? _buildVerificationPillHtml(c.statement_b) : '';
            const excerptA = c.statement_a?.transcript_excerpt || c.statement_a?.source_excerpt || '';
            const excerptB = c.statement_b?.transcript_excerpt || c.statement_b?.source_excerpt || '';
            return `
                <div class="contradiction-card ${c.flagged ? 'contradiction-flagged' : ''}">
                    <div class="contradiction-header">
                        <strong>Topic: ${escapeHtml(c.topic || 'Divergent Argument')}</strong>
                        <div style="display:flex; gap:6px; align-items:center; flex-wrap:wrap;">
                            ${topVerify}
                            <span class="pill-tag">${escapeHtml(c.tension_type || 'Nuance Contrast')}</span>
                        </div>
                    </div>
                    <div class="contradiction-statements-grid">
                        <div class="statement-box">
                            <div style="display:flex; align-items:center; justify-content:space-between; gap:6px;">
                                <span class="moment-badge">${escapeHtml(c.statement_a?.timestamp || 'Point A')}</span>
                                ${verifyA}
                            </div>
                            <p class="mt-8">"${escapeHtml(c.statement_a?.text || '')}"</p>
                            ${excerptA ? `<p class="text-muted font-sm mt-4"><em>Transcript:</em> "${escapeHtml(excerptA)}"</p>` : ''}
                            <button class="timestamp-pill mt-8" onclick="jumpToSecond(${secA})">▶ Jump</button>
                        </div>
                        <div class="statement-box">
                            <div style="display:flex; align-items:center; justify-content:space-between; gap:6px;">
                                <span class="moment-badge">${escapeHtml(c.statement_b?.timestamp || 'Point B')}</span>
                                ${verifyB}
                            </div>
                            <p class="mt-8">"${escapeHtml(c.statement_b?.text || '')}"</p>
                            ${excerptB ? `<p class="text-muted font-sm mt-4"><em>Transcript:</em> "${escapeHtml(excerptB)}"</p>` : ''}
                            <button class="timestamp-pill mt-8" onclick="jumpToSecond(${secB})">▶ Jump</button>
                        </div>
                    </div>
                    ${c.nuance ? `<p class="text-muted font-sm mt-8"><em>Nuance explanation:</em> ${escapeHtml(c.nuance)}</p>` : ''}
                </div>
            `;
        }).join('');

    if (list) list.innerHTML = html;
    if (primaryList) primaryList.innerHTML = html;
}

function renderSpeakers(speakers) {
    const grid = document.getElementById('speakersGrid');
    if (!grid) return;

    if (!speakers || !speakers.length) {
        grid.innerHTML = '<p class="text-muted">No speaker breakdown available.</p>';
        return;
    }

    grid.innerHTML = speakers.map(sp => {
        const pct = (sp.percentage !== undefined && sp.percentage !== null) ? `${sp.percentage}%` : 'N/A';
        const words = sp.words_estimate ? `~${sp.words_estimate}` : 'N/A';
        const qCount = (sp.questions_count !== undefined && sp.questions_count !== null) ? sp.questions_count : 'N/A';
        return `
            <div class="speaker-card">
                <h3 class="speaker-name">🎙️ ${escapeHtml(sp.speaker || 'Speaker')}</h3>
                <div class="speaker-role">${escapeHtml(sp.role || 'Contributor')}</div>
                <div class="speaker-stats">
                    <div><strong>${pct}</strong> Speaking Share</div>
                    <div><strong>${words}</strong> Words</div>
                    <div><strong>${qCount}</strong> Questions</div>
                </div>
            </div>
        `;
    }).join('');
}

function renderQuotes(quotes) {
    const list = document.getElementById('quotesList');
    const primaryList = document.getElementById('primaryResearchQuotesList');
    const items = Array.isArray(quotes) ? quotes : [];

    const html = !items.length
        ? '<p class="text-muted" style="padding:16px;">No verbatim quotes highlighted for this video.</p>'
        : items.map(q => {
            const sec = q.seconds !== undefined ? q.seconds : parseTimestampToSeconds(q.timestamp);
            return `
                <div class="quote-card">
                    <div class="quote-body">"${formatInlineMarkdown(q.quote || '')}"</div>
                    <div class="quote-meta">
                        <span class="quote-speaker">— ${escapeHtml(q.speaker || 'Speaker')}</span>
                        ${q.context ? `<span class="quote-context">(${escapeHtml(q.context)})</span>` : ''}
                    </div>
                    <div class="takeaway-footer mt-12">
                        <button class="timestamp-pill" onclick="jumpToSecond(${sec})">
                            <span>▶</span> ${escapeHtml(q.timestamp || '00:00')}
                        </button>
                        <button class="btn-hero btn-secondary-hero btn-sm" onclick="askCopilot('Analyze the context and significance of this quote by ${escapeJsString(q.speaker || 'the speaker')}: &quot;${escapeJsString(q.quote || '')}&quot;')">
                            Ask Copilot ✦
                        </button>
                    </div>
                </div>
            `;
        }).join('');

    if (list) list.innerHTML = html;
    if (primaryList) primaryList.innerHTML = html;
}


// ===== Mode 3: LEARN MODE =====
function renderDefinitions(definitions) {
    const grid = document.getElementById('definitionsGrid');
    const primaryGrid = document.getElementById('primaryLearnDefinitionsGrid');
    const items = Array.isArray(definitions) ? definitions : [];

    const html = !items.length
        ? '<p class="text-muted">No explicit conceptual definitions extracted.</p>'
        : items.map(d => {
            const sec = d.seconds !== undefined ? d.seconds : parseTimestampToSeconds(d.timestamp);
            return `
                <div class="definition-card">
                    <div>
                        <div class="definition-term">${formatCleanText(d.term)}</div>
                        <div class="definition-body">${formatInlineMarkdown(d.definition)}</div>
                    </div>
                    <div class="takeaway-footer mt-12">
                        <button class="timestamp-pill" onclick="jumpToSecond(${sec})">
                            <span>▶</span> ${escapeHtml(d.timestamp || '00:00')}
                        </button>
                    </div>
                </div>
            `;
        }).join('');

    if (grid) grid.innerHTML = html;
    if (primaryGrid) primaryGrid.innerHTML = html;
}

function renderStudyNotes(notes) {
    const container = document.getElementById('studyNotesContainer');
    const primaryContainer = document.getElementById('primaryLearnStudyNotesContainer');
    const items = Array.isArray(notes) ? notes : [];

    const html = !items.length
        ? '<p class="text-muted">Study notes unavailable.</p>'
        : items.map(n => `
            <div class="study-note-card">
                <div class="study-note-heading">📌 ${formatCleanText(n.heading || n.section_title || 'Key Module')}</div>
                <ul class="bullet-list-sm">
                    ${(n.bullets || n.detailed_bullets || []).map(b => `<li>${formatInlineMarkdown(b)}</li>`).join('')}
                </ul>
            </div>
        `).join('');

    if (container) container.innerHTML = html;
    if (primaryContainer) primaryContainer.innerHTML = html;
}

function setupFlashcards(flashcards) {
    window.currentFlashcardsDeck = flashcards || [];
    currentFlashcardIdx = 0;
    renderCurrentFlashcard();
}

function renderCurrentFlashcard() {
    const deck = window.currentFlashcardsDeck || [];
    const cardEl = document.getElementById('activeFlashcard');
    const counter = document.getElementById('flashcardCounterBadge');
    if (!cardEl) return;

    if (cardEl.classList.contains('flipped')) cardEl.classList.remove('flipped');

    if (!deck.length) {
        const tag = document.getElementById('flashcardConceptTag');
        const front = document.getElementById('flashcardFrontText');
        const back = document.getElementById('flashcardBackText');
        if (tag) tag.textContent = 'Flashcards';
        if (front) front.textContent = 'No flashcards generated for this video.';
        if (back) back.textContent = 'Flashcards unavailable.';
        if (counter) counter.textContent = '0 of 0';
        return;
    }

    const card = deck[currentFlashcardIdx];
    document.getElementById('flashcardConceptTag').textContent = formatCleanText(card.concept || `Card ${currentFlashcardIdx + 1}`);
    document.getElementById('flashcardFrontText').textContent = formatCleanText(card.front || card.front_question || 'Question');
    document.getElementById('flashcardBackText').textContent = formatCleanText(card.back || card.back_answer || 'Answer');

    if (counter) counter.textContent = `Card ${currentFlashcardIdx + 1} of ${deck.length}`;
}

function flipCurrentFlashcard() {
    const card = document.getElementById('activeFlashcard');
    if (card) card.classList.toggle('flipped');
}

function nextFlashcard() {
    const deck = window.currentFlashcardsDeck || [];
    if (!deck.length) return;
    currentFlashcardIdx = (currentFlashcardIdx + 1) % deck.length;
    renderCurrentFlashcard();
}

function prevFlashcard() {
    const deck = window.currentFlashcardsDeck || [];
    if (!deck.length) return;
    currentFlashcardIdx = (currentFlashcardIdx - 1 + deck.length) % deck.length;
    renderCurrentFlashcard();
}

function setupQuiz(quiz) {
    const container = document.getElementById('quizContainer');
    if (!container) return;

    window.currentQuizQuestions = quiz || [];
    quizUserScore = 0;
    quizAnsweredCount = 0;
    const badge = document.getElementById('quizScoreBadge');
    if (badge) badge.textContent = `Score: 0/${window.currentQuizQuestions.length}`;

    if (!window.currentQuizQuestions.length) {
        container.innerHTML = '<p class="text-muted">No quiz generated for this video.</p>';
        return;
    }

    const defaultBloomLevels = ['Remember', 'Understand', 'Apply', 'Evaluate'];

    container.innerHTML = window.currentQuizQuestions.map((q, qIdx) => {
        const bloomLevel = q.bloom_level || defaultBloomLevels[qIdx % defaultBloomLevels.length];
        return `
            <div class="quiz-card" id="quiz-card-${qIdx}">
                <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:8px; flex-wrap:wrap; gap:6px;">
                    <span class="quiz-bloom-badge">🎓 Bloom's: ${escapeHtml(bloomLevel)}</span>
                    <span style="font-size:11px; color:var(--text-muted);">Question ${qIdx + 1} of ${window.currentQuizQuestions.length}</span>
                </div>
                <div class="quiz-q-title">Q${qIdx + 1}: ${formatInlineMarkdown(q.question)}</div>
                <div class="quiz-options-list">
                    ${(q.options || []).map((opt, optIdx) => `
                        <button class="quiz-opt-btn" onclick="selectQuizAnswer(${qIdx}, ${optIdx}, ${q.correct_index})" id="qopt-${qIdx}-${optIdx}">
                            ${String.fromCharCode(65 + optIdx)}. ${formatInlineMarkdown(opt)}
                        </button>
                    `).join('')}
                </div>
                <div class="quiz-explanation-box" id="quiz-exp-${qIdx}">
                    <strong>Explanation:</strong> ${escapeHtml(q.explanation || '')}
                </div>
            </div>
        `;
    }).join('');
}

function selectQuizAnswer(qIdx, selectedOptIdx, correctIdx) {
    const card = document.getElementById(`quiz-card-${qIdx}`);
    if (!card || card.getAttribute('data-answered')) return;

    card.setAttribute('data-answered', 'true');
    quizAnsweredCount++;

    const isCorrect = selectedOptIdx === correctIdx;
    if (isCorrect) {
        quizUserScore++;
    } else {
        card.classList.add('shake');
        setTimeout(() => card.classList.remove('shake'), 400);
    }

    const badge = document.getElementById('quizScoreBadge');
    if (badge) {
        badge.textContent = `Score: ${quizUserScore}/${window.currentQuizQuestions.length}`;
        badge.classList.add('score-bump');
        setTimeout(() => badge.classList.remove('score-bump'), 400);
    }

    // Color buttons
    card.querySelectorAll('.quiz-opt-btn').forEach((btn, idx) => {
        btn.disabled = true;
        if (idx === correctIdx) {
            btn.classList.add('correct');
        } else if (idx === selectedOptIdx) {
            btn.classList.add('incorrect');
        }
    });

    // Reveal explanation
    const exp = document.getElementById(`quiz-exp-${qIdx}`);
    if (exp) exp.style.display = 'block';
}

// ===== Mode 4: CREATE / ACT MODE =====
function renderViralClips(clips) {
    const grid = document.getElementById('viralClipsGrid');
    if (!grid) return;

    if (!clips.length) {
        grid.innerHTML = '<p class="text-muted">No viral clip segments generated.</p>';
        return;
    }

    grid.innerHTML = clips.map(c => {
        const startSec = c.start_seconds || parseTimestampToSeconds(c.start_time);
        return `
            <div class="viral-clip-card">
                <div>
                    <div style="display:flex; justify-content:space-between; align-items:center;">
                        <span class="viral-score-tag">${c.viral_score !== undefined && c.viral_score !== null ? `⚡ ${c.viral_score}/100 VIRAL SCORE` : 'Clip Highlight'}</span>
                        <button class="timestamp-pill" onclick="jumpToSecond(${startSec})">
                            <span>▶</span> ${escapeHtml(c.start_time || '')} - ${escapeHtml(c.end_time || '')}
                        </button>
                    </div>
                    <h4 class="mt-8" style="color:var(--text-primary); font-size:14.5px;">${escapeHtml(c.title)}</h4>
                    <div class="viral-hook-text">"${escapeHtml(c.hook)}"</div>
                    <p class="text-muted font-sm">${escapeHtml(c.rationale || '')}</p>
                </div>
                <div class="mt-16 flex-row-gap">
                    <button class="btn-hero btn-primary-hero btn-sm" onclick="jumpToSecond(${startSec})">
                        ▶ Preview Clip
                    </button>
                    <button class="btn-hero btn-secondary-hero btn-sm" onclick="copyWithFeedback('${escapeJsString(c.hook)}', this, 'Hook copied!')">
                        Copy Hook
                    </button>
                </div>
            </div>
        `;
    }).join('');
}

function renderSocialPosts(social, rawChapters) {
    const threadBox = document.getElementById('twitterThreadBox');
    if (threadBox) {
        const tweets = social.twitter_thread || [];
        threadBox.textContent = tweets.join('\n\n---\n\n');
    }

    const linkedInBox = document.getElementById('linkedinPostBox');
    if (linkedInBox) {
        linkedInBox.textContent = social.linkedin_post || '';
    }

    const newsBox = document.getElementById('newsletterDraftBox');
    if (newsBox) {
        const ne = social.newsletter_edition || {};
        newsBox.textContent = `SUBJECT: ${ne.subject || 'Executive Briefing'}\n\n${ne.intro || ''}\n\nKey Takeaways:\n${(ne.key_bullets || []).map(b => '• ' + b).join('\n')}\n\nAction Item:\n${ne.action_item || ''}`;
    }

    const chaptersBox = document.getElementById('rawChaptersBox');
    if (chaptersBox) {
        chaptersBox.textContent = rawChapters || 'No chapters available.';
    }
}

function copyTwitterThread(btn) {
    const t = document.getElementById('twitterThreadBox');
    if (t) copyWithFeedback(t.textContent, btn, 'Twitter thread copied!');
}
function copyLinkedInPost(btn) {
    const l = document.getElementById('linkedinPostBox');
    if (l) copyWithFeedback(l.textContent, btn, 'LinkedIn post copied!');
}
function copyNewsletterDraft(btn) {
    const n = document.getElementById('newsletterDraftBox');
    if (n) copyWithFeedback(n.textContent, btn, 'Newsletter draft copied!');
}
function copyYouTubeChapters(btn) {
    const c = document.getElementById('rawChaptersBox');
    if (c) copyWithFeedback(c.textContent, btn, 'YouTube chapters copied!');
}
function copyStudyNotes(btn) {
    const container = document.getElementById('primaryLearnStudyNotesContainer') || document.getElementById('studyNotesContainer');
    if (container) copyWithFeedback(container.innerText, btn, 'Study notes copied!');
}

// ===== Mode 5: COMPARE MODE =====
function openCompareModal() {
    switchMainMode('compare');
}

function populateCompareDropdown() {
    const select = document.getElementById('compareSelectVideoB');
    if (!select) return;

    try {
        const raw = localStorage.getItem(getHistoryStorageKey());
        const list = raw ? JSON.parse(raw) : [];
        const curId = currentAnalysis?._meta?.video_id;

        const otherVideos = list.filter(v => v._meta?.video_id !== curId);
        if (!otherVideos.length) {
            select.innerHTML = '<option value="">-- No other videos in history. Analyze a 2nd video first! --</option>';
            return;
        }

        select.innerHTML = '<option value="">-- Select a video from your history --</option>' + 
            otherVideos.map(v => `<option value="${v._meta?.video_id}">${escapeHtml(v._meta?.title || 'Video')}</option>`).join('');
    } catch (e) {
        console.error(e);
    }
}

async function runVideoComparison() {
    const select = document.getElementById('compareSelectVideoB');
    const videoIdB = select?.value;

    if (!videoIdB || !currentAnalysis) {
        showToast('⚠️ Please select a second video from the dropdown first.', 'warning');
        return;
    }

    const raw = localStorage.getItem(getHistoryStorageKey());
    const list = raw ? JSON.parse(raw) : [];
    let videoB = list.find(v => v._meta?.video_id === videoIdB);

    if (!videoB) {
        try {
            const r = await fetch(`/api/analysis/${encodeURIComponent(videoIdB)}`);
            if (r.ok) videoB = await r.json();
        } catch (e) {}
    }

    if (!videoB) {
        showToast('❌ Could not find selected video in history.', 'error');
        return;
    }

    showToast('⚖️ Synthesizing cross-video comparative intelligence...', 'info');

    try {
        const res = await fetch('/api/compare', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                video_id_a: currentAnalysis._meta?.video_id,
                video_id_b: videoIdB,
                video_a: currentAnalysis,
                video_b: videoB
            })
        });

        const data = await res.json();
        if (data.error) throw new Error(data.error);

        renderComparisonResults(data, currentAnalysis._meta?.title, videoB._meta?.title);
        showToast('✓ Comparison matrix ready!', 'success');
    } catch (err) {
        showToast('❌ Comparison failed: ' + err.message, 'error');
    }
}

function renderComparisonResults(comp, titleA, titleB) {
    const container = document.getElementById('compareResultsContainer');
    if (!container) return;

    container.style.display = 'block';
    document.getElementById('thVideoA').textContent = titleA || comp.title_a || 'Video A';
    document.getElementById('thVideoB').textContent = titleB || comp.title_b || 'Video B';

    const tbody = document.getElementById('compareMatrixBody');
    if (tbody && comp.comparison_matrix) {
        tbody.innerHTML = comp.comparison_matrix.map(row => `
            <tr>
                <td><strong>${escapeHtml(row.dimension)}</strong></td>
                <td>${escapeHtml(row.video_a)}</td>
                <td>${escapeHtml(row.video_b)}</td>
            </tr>
        `).join('');
    }

    const themesList = document.getElementById('compareCommonThemesList');
    if (themesList && comp.common_themes) {
        themesList.innerHTML = comp.common_themes.map(t => `<li>${escapeHtml(t)}</li>`).join('');
    }

    const disList = document.getElementById('compareDisagreementsList');
    if (disList && comp.key_disagreements) {
        disList.innerHTML = comp.key_disagreements.map(d => `
            <div class="disagreement-item">
                <strong>Topic: ${escapeHtml(d.topic)}</strong>
                <p class="mt-4"><strong>Video A:</strong> ${escapeHtml(d.video_a_view)}</p>
                <p><strong>Video B:</strong> ${escapeHtml(d.video_b_view)}</p>
                <p class="text-muted font-sm mt-4"><em>Synthesis verdict:</em> ${escapeHtml(d.verdict || '')}</p>
            </div>
        `).join('');
    }

    const verdictEl = document.getElementById('compareVerdictText');
    if (verdictEl) verdictEl.textContent = comp.synthesis_verdict || '';
}

// ===== Command Palette (Ctrl+K) =====
const COMMANDS = [
    { title: "Analyze New Video URL...", sub: "Paste another YouTube link to analyze", badge: "Action", action: () => promptNewAnalysis() },
    { title: "Understand Mode", sub: "View overview, chapters, and score", badge: "Navigation", action: () => switchMainMode('understand') },
    { title: "Research Mode", sub: "View claims, entities, and contradictions", badge: "Navigation", action: () => switchMainMode('research') },
    { title: "Learn Mode", sub: "View definitions, notes, and quiz", badge: "Navigation", action: () => switchMainMode('learn') },
    { title: "Create / Act Mode", sub: "Curated shorts and social threads", badge: "Navigation", action: () => switchMainMode('create') },
    { title: "Compare Mode", sub: "Side-by-side cross-video matrix", badge: "Navigation", action: () => switchMainMode('compare') },
    { title: "Ask Copilot with Evidence", sub: "Grounded Q&A with timestamps", badge: "Copilot", action: () => switchMainMode('copilot') },
    { title: "Video Map Knowledge Graph", sub: "Jump to interactive concept network", badge: "Feature", action: () => scrollToElement('section-videomap') },
    { title: "Multi-Track Timeline", sub: "Inspect topics, speakers, and claims tracks", badge: "Feature", action: () => scrollToElement('section-multitrack') },
    { title: "Interactive Quiz", sub: "Test your video comprehension", badge: "Learn", action: () => { switchMainMode('learn'); scrollToElement('quizContainer'); } },
    { title: "Practice Flashcards", sub: "Flip through video revision cards", badge: "Learn", action: () => { switchMainMode('learn'); scrollToElement('activeFlashcard'); } },
    { title: "Viral Shorts Clip Ideas", sub: "Review curated Shorts hooks and scores", badge: "Create", action: () => { switchMainMode('create'); } },
    { title: "Export Detailed PDF", sub: "Download publication-grade intelligence dossier", badge: "Export", action: () => exportDetailedPDF() },
    { title: "Share Public Dossier Link", sub: "Copy https://domain/v/<id> link to clipboard", badge: "Share", action: () => shareDossier() },
    { title: "Copy Summary", sub: "Copy executive synthesis to clipboard", badge: "Share", action: () => copyShareableSummary() },
    { title: "Copy YouTube Chapters", sub: "Copy timestamp chapters description", badge: "Create", action: () => copyYouTubeChapters() }
];

let selectedCommandIdx = 0;

function setupCommandPalette() {
    renderCommandPaletteResults(COMMANDS);

    const input = document.getElementById('cmdPaletteInput');
    if (input) {
        input.addEventListener('keydown', (e) => {
            const list = window.currentFilteredCommands || COMMANDS;
            if (!list.length) return;

            if (e.key === 'ArrowDown') {
                e.preventDefault();
                selectedCommandIdx = (selectedCommandIdx + 1) % list.length;
                updateCommandSelection();
            } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                selectedCommandIdx = (selectedCommandIdx - 1 + list.length) % list.length;
                updateCommandSelection();
            } else if (e.key === 'Enter') {
                e.preventDefault();
                executeCommand(selectedCommandIdx);
            }
        });
    }
}

function updateCommandSelection() {
    document.querySelectorAll('.cmd-item').forEach((item, idx) => {
        item.classList.toggle('active', idx === selectedCommandIdx);
        if (idx === selectedCommandIdx) {
            item.scrollIntoView({ block: 'nearest' });
        }
    });
}

function toggleCommandPalette() {
    const backdrop = document.getElementById('cmdPaletteBackdrop');
    if (backdrop) {
        if (backdrop.classList.contains('open')) {
            closeCommandPalette();
        } else {
            openCommandPalette();
        }
    }
}

function openCommandPalette() {
    const backdrop = document.getElementById('cmdPaletteBackdrop');
    const input = document.getElementById('cmdPaletteInput');
    if (backdrop && input) {
        backdrop.classList.add('open');
        input.value = '';
        selectedCommandIdx = 0;
        renderCommandPaletteResults(COMMANDS);
        setTimeout(() => input.focus(), 50);
    }
}

function closeCommandPalette(e) {
    if (e && e.target && e.target.id !== 'cmdPaletteBackdrop' && !e.target.classList.contains('cmd-esc-tag')) return;
    const backdrop = document.getElementById('cmdPaletteBackdrop');
    if (backdrop) backdrop.classList.remove('open');
}

function filterCommandPalette(query) {
    const q = (query || '').toLowerCase().trim();
    selectedCommandIdx = 0;
    if (!q) {
        renderCommandPaletteResults(COMMANDS);
        return;
    }
    const filtered = COMMANDS.filter(cmd => 
        cmd.title.toLowerCase().includes(q) || 
        cmd.sub.toLowerCase().includes(q) || 
        cmd.badge.toLowerCase().includes(q)
    );
    renderCommandPaletteResults(filtered);
}

function renderCommandPaletteResults(list) {
    const container = document.getElementById('cmdResultsList');
    if (!container) return;

    if (!list.length) {
        container.innerHTML = '<div style="padding: 16px 20px; color: var(--text-muted);">No matching commands found.</div>';
        return;
    }

    container.innerHTML = list.map((cmd, idx) => `
        <div class="cmd-item ${idx === selectedCommandIdx ? 'active' : ''}" onclick="executeCommand(${idx})">
            <div class="cmd-item-left">
                <span class="cmd-item-icon">✦</span>
                <div>
                    <div class="cmd-item-title">${escapeHtml(cmd.title)}</div>
                    <div class="cmd-item-sub">${escapeHtml(cmd.sub)}</div>
                </div>
            </div>
            <span class="cmd-item-badge">${escapeHtml(cmd.badge)}</span>
        </div>
    `).join('');

    window.currentFilteredCommands = list;
}

function executeCommand(idx) {
    const list = window.currentFilteredCommands || COMMANDS;
    const cmd = list[idx];
    if (cmd && typeof cmd.action === 'function') {
        const backdrop = document.getElementById('cmdPaletteBackdrop');
        if (backdrop) backdrop.classList.remove('open');
        cmd.action();
    }
}

// ===== Mode 6: AI Copilot & Evidence Grounding =====
function renderCopilotPrecomputed(briefing) {
    const sec = document.getElementById('copilotPrecomputedSection');
    const container = document.getElementById('copilotPrecomputedCards');
    if (!sec || !container) return;

    const qas = briefing?.precomputed_qa || [];
    if (!qas || qas.length === 0) {
        sec.style.display = 'none';
        return;
    }

    sec.style.display = 'block';
    container.innerHTML = qas.map(qa => `
        <div style="background:rgba(255,255,255,0.03); border:1px solid rgba(255,255,255,0.08); border-radius:8px; padding:12px; display:flex; flex-direction:column; justify-content:space-between; gap:8px;">
            <div>
                <div style="font-size:12px; font-weight:600; color:#fff; margin-bottom:4px;">${escapeHtml(qa.question)}</div>
                <div style="font-size:12px; color:var(--text-muted); line-height:1.4;">${formatInlineMarkdown(qa.answer)}</div>
            </div>
            <div style="display:flex; justify-content:space-between; align-items:center; margin-top:4px;">
                <button class="timestamp-pill" onclick="jumpToSecond(parseTimestampToSeconds('${qa.timestamp || "00:00"}'))" style="font-size:11px;">
                    ▶ ${escapeHtml(qa.timestamp || '00:00')}
                </button>
                <button class="btn-hero btn-secondary-hero btn-sm" onclick="askCopilot('Elaborate further on: ${escapeJsString(qa.question)}')">
                    Follow-up ✦
                </button>
            </div>
        </div>
    `).join('');
}

function askCopilot(question) {
    switchMainMode('copilot');
    const input = document.getElementById('copilotQueryInput');
    if (input) {
        input.value = question;
        handleCopilotSubmit(new Event('submit'));
    }
}

async function handleCopilotSubmit(e) {
    if (e) e.preventDefault();
    const input = document.getElementById('copilotQueryInput');
    const query = input.value.trim();
    if (!query || !currentAnalysis) return;

    const evidenceMode = document.getElementById('evidenceModeToggle')?.checked !== false;

    // Append to local multi-turn history
    copilotChatHistory.push({ role: 'user', content: query });

    // Append User Message in UI
    appendCopilotMessage('user', query);
    input.value = '';

    // Append AI Loading Indicator
    const loaderId = appendCopilotMessage('ai', '<span class="copilot-thinking-pulse">✦ Cross-referencing verified SQLite dossier, timestamps &amp; transcript...</span>', true);

    try {
        const res = await fetch('/api/chat', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                question: query,
                mode: evidenceMode ? "evidence" : "general",
                history: copilotChatHistory.slice(-6),
                title: currentAnalysis._meta?.title || currentAnalysis.video_overview?.title || '',
                video_id: currentAnalysis._meta?.video_id || '',
                author: currentAnalysis._meta?.author || currentAnalysis.video_overview?.channel || '',
                duration: currentAnalysis._meta?.duration || '',
                summary: currentAnalysis.video_overview?.summary || '',
                key_takeaways: currentAnalysis.key_takeaways || currentAnalysis.core_takeaways || [],
                chapters: currentAnalysis.chapters || currentAnalysis.timeline || [],
                claims: currentAnalysis.claims || [],
                quotes: currentAnalysis.quotes || [],
                insights: currentAnalysis.insights || [],
                concepts: currentAnalysis.learning?.study_notes || currentAnalysis.deep_dive_concepts || [],
                definitions: currentAnalysis.learning?.key_definitions || [],
                snippets: currentAnalysis._transcript_sample || []
            })
        });

        const data = await res.json();
        if (!res.ok || data.error) {
            updateCopilotMessage(loaderId, `<p class="chat-p text-danger">${escapeHtml(data.error || 'Copilot request failed.')}</p>`);
            return;
        }
        if (data.answer) {
            copilotChatHistory.push({ role: 'model', content: data.answer });
            updateCopilotMessage(loaderId, formatCopilotAnswer(data.answer, data.citations || [], data.grounding_summary || null));
        } else {
            updateCopilotMessage(loaderId, '<p class="chat-p">I could not find a specific answer to that in the video.</p>');
        }
    } catch (err) {
        updateCopilotMessage(loaderId, '<p class="chat-p text-danger">Error connecting to AI Copilot: ' + escapeHtml(err.message) + '</p>');
    }
}

function appendCopilotMessage(role, content, isHtml = false) {
    const container = document.getElementById('copilotMessages');
    const msgId = 'msg-' + Date.now();
    const msg = document.createElement('div');
    msg.id = msgId;
    msg.className = `chat-msg ${role === 'user' ? 'user-msg' : 'ai-msg'}`;
    const bodyHtml = isHtml ? content : escapeHtml(content);
    msg.innerHTML = `
        <div class="msg-author">${role === 'user' ? '👤 You' : '✦ LensYou Grounded Copilot'}</div>
        <div class="msg-content">${bodyHtml}</div>
    `;
    container.appendChild(msg);
    container.scrollTop = container.scrollHeight;
    return msgId;
}

function updateCopilotMessage(msgId, formattedHtml) {
    const el = document.getElementById(msgId);
    if (el) {
        el.querySelector('.msg-content').innerHTML = formattedHtml;
    }
}

function formatCopilotAnswer(rawText, citations = [], groundingSummary = null) {
    if (!rawText) return '';
    let text = rawText.trim();

    // 1. Convert markdown headers (deep to shallow, supporting #### and up)
    text = text.replace(/^######\s*(.+)$/gm, '<h6 class="chat-h6">$1</h6>');
    text = text.replace(/^#####\s*(.+)$/gm, '<h6 class="chat-h6">$1</h6>');
    text = text.replace(/^####\s*(.+)$/gm, '<h5 class="chat-h5">$1</h5>');
    text = text.replace(/^###\s*(.+)$/gm, '<h5 class="chat-h5">$1</h5>');
    text = text.replace(/^##\s*(.+)$/gm, '<h4 class="chat-h4">$1</h4>');
    text = text.replace(/^#\s*(.+)$/gm, '<h3 class="chat-h3">$1</h3>');
    // Strip any lingering hashtag prefixes at the start of a line
    text = text.replace(/^#+\s*/gm, '');

    // 2. Line-by-line list and paragraph processor
    const lines = text.split('\n');
    let inUl = false;
    let inOl = false;
    const processed = [];

    for (let rawLine of lines) {
        let line = rawLine.trim();
        if (!line) {
            if (inUl) { processed.push('</ul>'); inUl = false; }
            if (inOl) { processed.push('</ol>'); inOl = false; }
            continue;
        }

        const bulletMatch = line.match(/^[\*\-]\s+(.+)$/);
        const numMatch = line.match(/^(\d+)\.\s+(.+)$/);

        if (bulletMatch) {
            if (!inUl) {
                if (inOl) { processed.push('</ol>'); inOl = false; }
                processed.push('<ul class="chat-ul">');
                inUl = true;
            }
            processed.push('<li>' + bulletMatch[1] + '</li>');
        } else if (numMatch) {
            if (!inOl) {
                if (inUl) { processed.push('</ul>'); inUl = false; }
                processed.push('<ol class="chat-ol">');
                inOl = true;
            }
            processed.push('<li>' + numMatch[2] + '</li>');
        } else {
            if (inUl) { processed.push('</ul>'); inUl = false; }
            if (inOl) { processed.push('</ol>'); inOl = false; }
            if (line.startsWith('<h') || line.startsWith('<blockquote') || line.startsWith('<table')) {
                processed.push(line);
            } else {
                processed.push('<p class="chat-p">' + line + '</p>');
            }
        }
    }
    if (inUl) processed.push('</ul>');
    if (inOl) processed.push('</ol>');

    let html = processed.join('');

    // 3. Convert markdown bold **text** to <strong>text</strong>
    html = html.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');

    // 4. Convert inline code `code`
    html = html.replace(/`([^`]+)`/g, '<code class="chat-code">$1</code>');

    // Build citation lookup by normalized timestamp
    const _normalizeTsKey = (ts) => {
        const parts = String(ts || '').trim().split(':');
        if (parts.length === 2 || parts.length === 3) {
            return parts.map(p => p.padStart(2, '0')).join(':');
        }
        return String(ts || '').trim();
    };
    const citationByTs = {};
    if (Array.isArray(citations)) {
        citations.forEach(c => {
            if (c && c.timestamp) {
                const rawKey = c.timestamp;
                const normKey = _normalizeTsKey(rawKey);
                if (!citationByTs[rawKey]) citationByTs[rawKey] = c;
                if (normKey && !citationByTs[normKey]) citationByTs[normKey] = c;
            }
        });
    }

    // 5. Convert [MM:SS] or [HH:MM:SS] timestamps to verified or flagged pills
    html = html.replace(/\[(\d{1,2}:\d{2}(?::\d{2})?)\]/g, (match, timeStr) => {
        const sec = parseTimestampToSeconds(timeStr);
        const cit = citationByTs[timeStr] || citationByTs[_normalizeTsKey(timeStr)];
        if (cit && (cit.valid === false || cit.flagged === true || cit.grounding_status === 'INVALID_TIMESTAMP' || cit.grounding_status === 'MISMATCHED_EVIDENCE' || cit.grounding_status === 'UNVERIFIED_NO_TRANSCRIPT')) {
            const statusLabel = cit.grounding_status || 'UNVERIFIED';
            const note = cit.error || cit.transcript_excerpt || 'Citation could not be verified against transcript';
            return `<button class="timestamp-pill citation-flagged" onclick="jumpToSecond(${sec})" title="${escapeHtml(statusLabel + ': ' + note)}">⚠ ${escapeHtml(timeStr)} (${escapeHtml(statusLabel)})</button>`;
        }
        const excerptTip = cit && cit.transcript_excerpt ? `Transcript: "${cit.transcript_excerpt}"` : `Jump to ${timeStr} in video`;
        return `<button class="timestamp-pill citation-verified" onclick="jumpToSecond(${sec})" title="${escapeHtml(excerptTip)}">▶ ${escapeHtml(timeStr)} ↗</button>`;
    });

    // 6. Clean up any remaining stray asterisks
    html = html.replace(/\*\*/g, '');

    // 7. Render Copilot Grounding Summary & Flagged Citation Notes if provided
    if (groundingSummary || (Array.isArray(citations) && citations.length > 0)) {
        const gs = groundingSummary || {};
        const gsStatus = (gs.grounding_status || '').toUpperCase();
        const isFlaggedSummary = gsStatus && gsStatus !== 'VERIFIED';
        const validCount = gs.valid_citations ?? citations.filter(c => c.valid !== false).length;
        const totalCount = gs.total_citations ?? citations.length;
        const mismatchedCount = gs.mismatched_citations || 0;
        const invalidCount = gs.invalid_citations || 0;
        const ungroundedCount = gs.ungrounded_sentences_count || 0;
        const confText = (typeof gs.grounding_confidence === 'number')
            ? `${Math.round(gs.grounding_confidence * 100)}% grounded`
            : '';

        const flaggedCits = (citations || []).filter(c => c.valid === false || c.flagged === true || c.grounding_status === 'INVALID_TIMESTAMP' || c.grounding_status === 'MISMATCHED_EVIDENCE');
        const validCits = (citations || []).filter(c => c.valid === true && !c.flagged && c.transcript_excerpt);

        html += `<div class="copilot-grounding-summary ${isFlaggedSummary ? 'grounding-warning' : 'grounding-ok'}">`;
        html += `<div class="grounding-summary-header">`;
        html += `<span class="verify-badge ${isFlaggedSummary ? 'verify-ungrounded' : 'verify-verified'}">${isFlaggedSummary ? '⚠' : '✓'} ${escapeHtml(gsStatus || 'GROUNDED')}</span>`;
        html += `<span>${validCount}/${totalCount} citations verified${confText ? ' • ' + confText : ''}</span>`;
        if (mismatchedCount > 0 || invalidCount > 0 || ungroundedCount > 0) {
            html += `<span class="grounding-warnings-meta">(${invalidCount} invalid, ${mismatchedCount} mismatched, ${ungroundedCount} uncited statements)</span>`;
        }
        html += `</div>`;

        if (flaggedCits.length > 0) {
            html += `<div class="grounding-flagged-notes">`;
            flaggedCits.forEach(fc => {
                html += `<div class="grounding-flagged-item">⚠ <strong>[${escapeHtml(fc.timestamp || '?')}] ${escapeHtml(fc.grounding_status || 'FLAGGED')}:</strong> ${escapeHtml(fc.error || 'Transcript excerpt at timestamp does not support cited statement.')}</div>`;
            });
            html += `</div>`;
        }

        if (validCits.length > 0) {
            html += `<div class="grounding-valid-excerpts">`;
            validCits.slice(0, 4).forEach(vc => {
                const sec = vc.seconds !== undefined ? vc.seconds : parseTimestampToSeconds(vc.timestamp);
                html += `<button class="grounding-excerpt-chip" onclick="jumpToSecond(${sec})" title="${escapeHtml(vc.transcript_excerpt)}">▶ ${escapeHtml(vc.timestamp)}: "${escapeHtml(vc.transcript_excerpt.slice(0, 80))}${vc.transcript_excerpt.length > 80 ? '...' : ''}"</button>`;
            });
            html += `</div>`;
        }
        html += `</div>`;
    }

    return html;
}

// ===== Video Jumper & Synchronized In-App Player =====
function toggleEmbeddedPlayer(forceOpen = null) {
    const container = document.getElementById('embeddedPlayerContainer');
    const iframe = document.getElementById('lensyouIframePlayer');
    if (!container || !iframe || !currentAnalysis || !currentAnalysis._meta) return;

    const vidId = currentAnalysis._meta.video_id;
    const isCurrentlyOpen = container.style.display !== 'none';
    const shouldOpen = forceOpen !== null ? forceOpen : !isCurrentlyOpen;

    if (shouldOpen) {
        container.style.display = 'block';
        isPlayerOpen = true;
        if (!iframe.src || !iframe.src.includes(vidId)) {
            iframe.src = `https://www.youtube.com/embed/${vidId}?enablejsapi=1&autoplay=1&start=${Math.floor(currentPlayerSeconds)}`;
        }
        container.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    } else {
        container.style.display = 'none';
        isPlayerOpen = false;
        iframe.src = '';
    }
}

function seekVideoOffset(offsetSeconds) {
    currentPlayerSeconds = Math.max(0, currentPlayerSeconds + offsetSeconds);
    jumpToSecond(currentPlayerSeconds);
}

function jumpToSecond(seconds) {
    if (!currentAnalysis || !currentAnalysis._meta) return;
    const videoId = currentAnalysis._meta.video_id;
    const sec = Math.floor(Number(seconds) || 0);
    currentPlayerSeconds = sec;

    const container = document.getElementById('embeddedPlayerContainer');
    const iframe = document.getElementById('lensyouIframePlayer');
    const timeLabel = document.getElementById('playerCurrentTime');

    if (timeLabel) {
        timeLabel.innerText = `Synced at ${formatSeconds(sec)}`;
    }

    if (container && iframe) {
        container.style.display = 'block';
        isPlayerOpen = true;
        iframe.src = `https://www.youtube.com/embed/${videoId}?enablejsapi=1&autoplay=1&start=${sec}`;
        container.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        showToast(`🎬 Playing from ${formatSeconds(sec)} in player`, 'info');
        return;
    }

    const url = `https://www.youtube.com/watch?v=${videoId}&t=${sec}s`;
    window.open(url, '_blank');
}

function openVideoPlayer() {
    toggleEmbeddedPlayer();
}

// ===== LocalStorage History Manager =====
function initHistory() {
    renderHistoryDrawers();
}

function saveToHistory(analysis) {
    try {
        const key = getHistoryStorageKey();
        const raw = localStorage.getItem(key);
        let list = raw ? JSON.parse(raw) : [];

        const vid = analysis._meta?.video_id;
        list = list.filter(item => item._meta?.video_id !== vid);

        const compactItem = {
            _meta: analysis._meta,
            video_overview: analysis.video_overview,
            metrics: analysis.metrics,
            quality_scorecard: analysis.quality_scorecard,
            engagement_curve: analysis.engagement_curve,
            key_takeaways: analysis.key_takeaways,
            timeline: analysis.timeline,
            chapters: analysis.chapters,
            topics: analysis.topics,
            speakers: analysis.speakers,
            claims: analysis.claims,
            entities: analysis.entities,
            repetitions: analysis.repetitions,
            contradictions: analysis.contradictions,
            learning: analysis.learning,
            creator_repurposing: analysis.creator_repurposing,
            visual_moments: analysis.visual_moments,
            knowledge_graph: analysis.knowledge_graph,
            _transcript_sample: analysis._transcript_sample ? analysis._transcript_sample.slice(0, 100) : []
        };

        list.unshift(compactItem);
        if (list.length > 20) list = list.slice(0, 20);

        localStorage.setItem(key, JSON.stringify(list));
        renderHistoryDrawers();
    } catch (e) {
        console.warn('LocalStorage save failed:', e);
    }
}

async function renderHistoryDrawers() {
    let list = [];
    let serverReached = false;
    try {
        const res = await fetch('/api/history?action=process&limit=20');
        if (res.ok) {
            serverReached = true;
            const data = await res.json();
            if (data.items && data.items.length) {
                list = data.items.map(item => ({
                    _history_id: item.id || '',
                    _meta: {
                        video_id: item.content_id,
                        title: item.content_title || item.query,
                        author: 'YouTube Creator',
                        duration: item.duration || 'N/A',
                        thumbnail_url: `https://img.youtube.com/vi/${item.content_id}/mqdefault.jpg`
                    }
                }));
                const badge = document.getElementById('historyBadge');
                if (badge) badge.textContent = data.total || list.length;
            } else {
                const badge = document.getElementById('historyBadge');
                if (badge) badge.textContent = '0';
            }
        }
    } catch (e) {
        console.warn('API history fetch fallback to localStorage:', e);
    }

    if (!serverReached && !list.length) {
        try {
            const raw = localStorage.getItem(getHistoryStorageKey());
            if (raw) list = JSON.parse(raw);
        } catch (e) {
            list = [];
        }
        const badge = document.getElementById('historyBadge');
        if (badge) badge.textContent = list.length;
    }

    const miniContainer = document.getElementById('sidebarHistoryList');
    if (miniContainer) {
        if (!list.length) {
            miniContainer.innerHTML = '<div class="empty-history-note">No recent analyses</div>';
        } else {
            miniContainer.innerHTML = list.slice(0, 5).map(item => `
                <div class="history-mini-item" onclick="loadFromHistory('${escapeJsString(item._meta?.video_id || '')}')">
                    <img src="${escapeHtml(item._meta?.thumbnail_url || '')}" class="history-thumb-mini" alt="Thumb" onerror="this.src='/static/logo.svg'">
                    <div class="history-meta-mini">
                        <div class="history-title-mini">${escapeHtml(item._meta?.title || 'Video')}</div>
                        <div class="history-time-mini">${escapeHtml(item._meta?.duration || '')}</div>
                    </div>
                </div>
            `).join('');
        }
    }

    const drawerContainer = document.getElementById('drawerHistoryList');
    if (drawerContainer) {
        if (!list.length) {
            drawerContainer.innerHTML = '<div class="empty-history-note">No saved analyses yet.</div>';
        } else {
            drawerContainer.innerHTML = list.map(item => {
                const vid = item._meta?.video_id || '';
                const hid = item._history_id || '';
                return `
                    <div class="history-drawer-item" onclick="loadFromHistory('${escapeJsString(vid)}'); toggleHistoryDrawer();">
                        <img src="${escapeHtml(item._meta?.thumbnail_url || '')}" class="drawer-thumb" alt="Thumb" onerror="this.src='/static/logo.svg'">
                        <div class="drawer-meta" style="flex:1; min-width:0;">
                            <div class="drawer-title">${escapeHtml(item._meta?.title || 'Video')}</div>
                            <div class="drawer-sub">${escapeHtml(item._meta?.author || '')} • ${escapeHtml(item._meta?.duration || '')}</div>
                        </div>
                        <button type="button" onclick="deleteHistoryOrDossierItem('${escapeJsString(vid)}', '${escapeJsString(hid)}', event)" title="Delete item" style="background:rgba(239,68,68,0.12); border:1px solid rgba(239,68,68,0.3); color:#fca5a5; border-radius:6px; padding:4px 7px; font-size:11px; cursor:pointer;">🗑️</button>
                    </div>
                `;
            }).join('');
        }
    }
}

async function loadFromHistory(videoId) {
    if (!videoId) return;
    try {
        // Always verify server ownership/access before serving any dossier
        showToast('⏳ Verifying access & retrieving video intelligence dossier...', 'info');
        const res = await fetch(`/api/analysis/${encodeURIComponent(videoId)}`);
        if (res.ok) {
            const fullData = await res.json();
            currentAnalysis = fullData;
            saveToHistory(fullData);
            renderDashboard(fullData);
            showScreen('dashboard');
            showToast('✓ Loaded dossier!', 'success');
            return;
        }
        if (res.status === 403) {
            // Remove unauthorized item from local storage if present
            try {
                const key = getHistoryStorageKey();
                const raw = localStorage.getItem(key);
                if (raw) {
                    const filtered = JSON.parse(raw).filter(i => i._meta?.video_id !== videoId);
                    localStorage.setItem(key, JSON.stringify(filtered));
                }
            } catch (e) {}
            showToast('❌ Access denied: This dossier is private.', 'error');
            return;
        }

        // If not cached on server, launch analysis
        showToast('Re-analyzing video...', 'info');
        startAnalysis(`https://www.youtube.com/watch?v=${videoId}`);

    } catch (e) {
        showToast('❌ Failed to load analysis: ' + e.message, 'error');
    }
}

function toggleHistoryDrawer() {
    const drawer = document.getElementById('historyDrawer');
    const overlay = document.getElementById('drawerOverlay');
    if (drawer && overlay) {
        drawer.classList.toggle('open');
        overlay.classList.toggle('open');
    }
}

// ===== Export PDF & Share =====
async function exportDetailedPDF() {
    if (!currentAnalysis) {
        showToast('⚠️ Please analyze a video first to export PDF.', 'warning');
        return;
    }

    showToast('⏳ Generating publication-grade PDF dossier...', 'info');

    try {
        const response = await fetch('/api/export-pdf', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(currentAnalysis)
        });

        if (!response.ok) {
            throw new Error('PDF generation failed on server.');
        }

        const blob = await response.blob();
        const url = window.URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.style.display = 'none';
        a.href = url;

        const title = currentAnalysis._meta?.title || 'analysis';
        const cleanTitle = title.replace(/[^a-zA-Z0-9_-]/g, '_').substring(0, 30);
        a.download = `LensYou_${cleanTitle}_Report.pdf`;

        document.body.appendChild(a);
        a.click();
        window.URL.revokeObjectURL(url);
        document.body.removeChild(a);

        showToast('✓ Detailed PDF downloaded successfully!', 'success');
    } catch (err) {
        showToast('❌ PDF Export failed: ' + err.message, 'error');
    }
}

function printReportPreview() {
    window.print();
}

function exportMarkdownDossier() {
    if (!currentAnalysis) {
        showToast('⚠️ Please analyze a video first to export Markdown.', 'warning');
        return;
    }
    const meta = currentAnalysis._meta || {};
    const overview = currentAnalysis.video_overview || {};
    const title = meta.title || overview.title || 'Video Intelligence Dossier';
    const author = meta.author || overview.channel || 'Unknown Creator';
    const duration = meta.duration || 'N/A';
    const cleanTitle = title.replace(/[^a-zA-Z0-9_-]/g, '_').substring(0, 30);

    let md = `# ${title}\n\n`;
    md += `**Creator**: ${author} | **Duration**: ${duration}\n`;
    md += `**URL**: ${meta.video_url || `https://www.youtube.com/watch?v=${meta.video_id}`}\n\n`;

    if (overview.summary) {
        md += `## Executive Summary\n\n${overview.summary}\n\n`;
    }

    if (currentAnalysis.key_takeaways && currentAnalysis.key_takeaways.length) {
        md += `## Key Strategic Takeaways\n\n`;
        currentAnalysis.key_takeaways.forEach((t, i) => {
            const point = typeof t === 'string' ? t : (t.point || t.takeaway || '');
            md += `${i + 1}. ${point}\n`;
        });
        md += `\n`;
    }

    if (currentAnalysis.chapters && currentAnalysis.chapters.length) {
        md += `## Smart Chapters & Timeline\n\n`;
        currentAnalysis.chapters.forEach(c => {
            const time = c.start_time || (c.start_seconds ? formatSeconds(c.start_seconds) : '00:00');
            md += `- **${time}** — ${c.title || 'Chapter'}\n`;
            if (c.summary) md += `  > ${c.summary}\n`;
        });
        md += `\n`;
    }

    if (currentAnalysis.learning && currentAnalysis.learning.flashcards) {
        md += `## Study Flashcards\n\n`;
        currentAnalysis.learning.flashcards.forEach((f, i) => {
            md += `### Card ${i + 1}: ${f.front || f.question || ''}\n`;
            md += `${f.back || f.answer || ''}\n\n`;
        });
    }

    const blob = new Blob([md], { type: 'text/markdown;charset=utf-8;' });
    const url = window.URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.style.display = 'none';
    a.href = url;
    a.download = `LensYou_${cleanTitle}_Dossier.md`;
    document.body.appendChild(a);
    a.click();
    window.URL.revokeObjectURL(url);
    document.body.removeChild(a);
    showToast('✓ Markdown dossier downloaded!', 'success');
}

function exportTranscriptCSV() {
    if (!currentAnalysis) {
        showToast('⚠️ Please analyze a video first to export Transcript CSV.', 'warning');
        return;
    }
    const meta = currentAnalysis._meta || {};
    const title = meta.title || 'transcript';
    const cleanTitle = title.replace(/[^a-zA-Z0-9_-]/g, '_').substring(0, 30);

    const segments = currentAnalysis._transcript_sample || currentAnalysis.timeline || [];
    let csv = 'Timestamp,Seconds,Text\n';

    if (segments.length > 0) {
        segments.forEach(s => {
            const time = s.timestamp || (s.start !== undefined ? formatSeconds(s.start) : '');
            const sec = s.seconds !== undefined ? s.seconds : (s.start !== undefined ? Math.floor(s.start) : 0);
            const text = (s.text || s.event || '').replace(/"/g, '""');
            csv += `"${time}",${sec},"${text}"\n`;
        });
    } else {
        csv += '"00:00",0,"Full transcript not available in memory."\n';
    }

    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
    const url = window.URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.style.display = 'none';
    a.href = url;
    a.download = `LensYou_${cleanTitle}_Transcript.csv`;
    document.body.appendChild(a);
    a.click();
    window.URL.revokeObjectURL(url);
    document.body.removeChild(a);
    showToast('✓ Transcript CSV downloaded!', 'success');
}

// ===== Shareable Dossier (Private-by-Default Token-Gated) & Deletion Controls =====
let currentShareState = { is_public: false, share_token: null, share_url: '' };

function getShareableDossierUrl() {
    if (currentShareState && currentShareState.share_url) return currentShareState.share_url;
    if (!currentAnalysis) return window.location.origin;
    const videoId = currentAnalysis._meta?.video_id || '';
    if (currentShareState && currentShareState.share_token && videoId) {
        return `${window.location.origin}/v/${videoId}?token=${encodeURIComponent(currentShareState.share_token)}`;
    }
    return videoId ? `${window.location.origin}/v/${videoId}` : window.location.href;
}

function shareDossier(btn = null) {
    if (!currentAnalysis) {
        showToast('Please analyze a video first to share its dossier.', 'warning');
        return;
    }
    openShareModal();
}

function _renderShareModalState(state) {
    currentShareState = state || { is_public: false, share_token: null, share_url: '' };
    const hasLink = Boolean(currentShareState.share_token || currentShareState.is_public);
    const badge = document.getElementById('shareStatusBadge');
    const urlBox = document.getElementById('shareUrlBox');
    const urlInput = document.getElementById('shareModalUrlInput');
    const socialSec = document.getElementById('shareSocialSection');
    const btnEnable = document.getElementById('btnEnableShareLink');
    const btnRevoke = document.getElementById('btnRevokeShareLink');

    if (badge) {
        badge.textContent = hasLink ? '🌐 Shared via Secret Link' : '🔒 Private (Only You)';
        badge.style.color = hasLink ? '#22C55E' : '#A1A1AA';
    }
    if (urlBox) urlBox.style.display = hasLink ? 'flex' : 'none';
    if (socialSec) socialSec.style.display = hasLink ? 'block' : 'none';
    if (btnRevoke) btnRevoke.style.display = hasLink ? 'inline-flex' : 'none';
    if (btnEnable) btnEnable.textContent = hasLink ? '🔄 Regenerate Share Link' : '🔗 Create / Enable Share Link';
    if (urlInput) {
        urlInput.value = hasLink ? (currentShareState.share_url || getShareableDossierUrl()) : '';
    }
}

async function openShareModal() {
    if (!currentAnalysis) return;
    const modal = document.getElementById('shareModal');
    if (!modal) return;

    const meta = currentAnalysis._meta || {};
    const title = meta.title || 'Video Dossier';
    const sub = document.getElementById('shareModalSubtitle');
    if (sub) sub.textContent = title;

    const nativeRow = document.getElementById('nativeShareRow');
    if (nativeRow) {
        nativeRow.style.display = navigator.share ? 'block' : 'none';
    }

    _renderShareModalState({ is_public: false, share_token: null, share_url: '' });
    modal.classList.add('open');

    const videoId = meta.video_id;
    if (videoId) {
        try {
            const res = await fetch(`/api/dossier/${encodeURIComponent(videoId)}/share`);
            if (res.ok) {
                const data = await res.json();
                const fullUrl = data.share_url || (data.share_token ? `${window.location.origin}/v/${videoId}?token=${encodeURIComponent(data.share_token)}` : '');
                _renderShareModalState({
                    is_public: Boolean(data.is_public),
                    share_token: data.share_token || null,
                    share_url: fullUrl
                });
            }
        } catch (e) {}
    }
}

async function toggleDossierShare(enabled = true) {
    const videoId = currentAnalysis?._meta?.video_id;
    if (!videoId) return;
    const regenerate = Boolean(currentShareState && currentShareState.share_token);
    try {
        const res = await fetch(`/api/dossier/${encodeURIComponent(videoId)}/share`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ enabled: Boolean(enabled), public_listing: false, regenerate })
        });
        const data = await res.json();
        if (!res.ok || data.error) {
            showToast(data.error || 'Unable to update sharing settings.', 'error');
            return;
        }
        const fullUrl = data.share_url || (data.share_token ? `${window.location.origin}/v/${videoId}?token=${encodeURIComponent(data.share_token)}` : '');
        _renderShareModalState({
            is_public: Boolean(data.is_public),
            share_token: data.share_token || null,
            share_url: fullUrl
        });
        if (fullUrl) {
            copyWithFeedback(fullUrl, null, 'Private share link enabled & copied!');
        }
    } catch (e) {
        showToast('Share update failed: ' + e.message, 'error');
    }
}

async function revokeDossierShare() {
    const videoId = currentAnalysis?._meta?.video_id;
    if (!videoId) return;
    try {
        const res = await fetch(`/api/dossier/${encodeURIComponent(videoId)}/share`, {
            method: 'DELETE'
        });
        if (!res.ok) {
            const data = await res.json().catch(() => ({}));
            showToast(data.error || 'Failed to revoke share link.', 'error');
            return;
        }
        _renderShareModalState({ is_public: false, share_token: null, share_url: '' });
        showToast('✓ Share link revoked. Dossier is now private.', 'success');
    } catch (e) {
        showToast('Revoke failed: ' + e.message, 'error');
    }
}

async function deleteCurrentDossier() {
    const videoId = currentAnalysis?._meta?.video_id;
    if (!videoId) return;
    if (!confirm('Permanently delete this dossier from your account?')) return;
    try {
        const res = await fetch(`/api/dossier/${encodeURIComponent(videoId)}`, { method: 'DELETE' });
        if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            showToast(err.error || 'Failed to delete dossier.', 'error');
            return;
        }
        try {
            const key = getHistoryStorageKey();
            const raw = localStorage.getItem(key);
            if (raw) {
                const filtered = JSON.parse(raw).filter(i => i._meta?.video_id !== videoId);
                localStorage.setItem(key, JSON.stringify(filtered));
            }
        } catch (e) {}
        currentAnalysis = null;
        renderHistoryDrawers();
        showScreen('landing');
        showToast('✓ Dossier deleted.', 'success');
    } catch (e) {
        showToast('Deletion failed: ' + e.message, 'error');
    }
}

async function deleteHistoryOrDossierItem(videoId, historyId, event) {
    if (event) event.stopPropagation();
    if (!confirm('Delete this saved item from your history?')) return;
    try {
        if (historyId) {
            await fetch(`/api/history/${encodeURIComponent(historyId)}`, { method: 'DELETE' });
        }
        if (videoId) {
            await fetch(`/api/dossier/${encodeURIComponent(videoId)}`, { method: 'DELETE' });
            try {
                const key = getHistoryStorageKey();
                const raw = localStorage.getItem(key);
                if (raw) {
                    const filtered = JSON.parse(raw).filter(i => i._meta?.video_id !== videoId);
                    localStorage.setItem(key, JSON.stringify(filtered));
                }
            } catch (e) {}
        }
        renderHistoryDrawers();
        showToast('✓ History item deleted.', 'success');
    } catch (e) {
        showToast('Delete failed: ' + e.message, 'error');
    }
}

function openPrivacyDataModal() {
    const modal = document.getElementById('privacyDataModal');
    if (modal) modal.classList.add('open');
}

function closePrivacyDataModal() {
    const modal = document.getElementById('privacyDataModal');
    if (modal) modal.classList.remove('open');
}

async function deleteAccountData(deleteAccount = false) {
    const msg = deleteAccount
        ? 'Permanently delete ALL your dossiers, history, and account? This cannot be undone.'
        : 'Permanently delete ALL your dossiers and history?';
    if (!confirm(msg)) return;
    try {
        const res = await fetch('/api/account/data', {
            method: 'DELETE',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ delete_account: Boolean(deleteAccount) })
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
            showToast(data.error || 'Failed to delete account data.', 'error');
            return;
        }
        clearUserLocalHistory(true);
        currentAnalysis = null;
        closePrivacyDataModal();
        if (deleteAccount) {
            currentUser = null;
            updateAuthUI(null);
        }
        await loadUserState();
        renderHistoryDrawers();
        showScreen('landing');
        showToast(deleteAccount ? '✓ Account and all personal data deleted.' : '✓ All personal dossiers and history deleted.', 'success');
    } catch (e) {
        showToast('Account deletion failed: ' + e.message, 'error');
    }
}

function closeShareModal() {
    const modal = document.getElementById('shareModal');
    if (modal) modal.classList.remove('open');
}

function copyShareUrlFromModal(btn) {
    const input = document.getElementById('shareModalUrlInput');
    const url = input ? input.value : getShareableDossierUrl();
    copyWithFeedback(url, btn, 'Public dossier link copied!');
}

function shareVia(channel) {
    if (!currentAnalysis) return;
    const meta = currentAnalysis._meta || {};
    const title = meta.title || 'Video';
    const summary = (currentAnalysis.video_overview?.summary || '').slice(0, 200);
    const shareUrl = getShareableDossierUrl();

    if (channel === 'whatsapp') {
        const text = `🎬 *${title}* — AI Video Intelligence Dossier\n${shareUrl}`;
        window.open(`https://api.whatsapp.com/send?text=${encodeURIComponent(text)}`, '_blank');
    } else if (channel === 'twitter') {
        const text = `Explore the AI intelligence dossier & study notes for "${title}" on @LensYou:`;
        window.open(`https://twitter.com/intent/tweet?text=${encodeURIComponent(text)}&url=${encodeURIComponent(shareUrl)}`, '_blank');
    } else if (channel === 'linkedin') {
        window.open(`https://www.linkedin.com/sharing/share-offsite/?url=${encodeURIComponent(shareUrl)}`, '_blank');
    } else if (channel === 'summary') {
        copyShareableSummary();
        closeShareModal();
    }
}

function triggerNativeShare() {
    if (!navigator.share || !currentAnalysis) return;
    const meta = currentAnalysis._meta || {};
    const title = meta.title || 'Video';
    const shareUrl = getShareableDossierUrl();

    navigator.share({
        title: `LensYou: ${title}`,
        text: `Explore the AI intelligence dossier and study notes for "${title}":`,
        url: shareUrl
    }).catch(err => {
        if (err.name !== 'AbortError') {
            copyWithFeedback(shareUrl, null, 'Public dossier link copied to clipboard!');
        }
    });
}

function copyShareableSummary(btn = null) {
    if (!currentAnalysis) {
        showToast('Please analyze a video first to copy intelligence.', 'warning');
        return;
    }
    const title = currentAnalysis._meta?.title || 'Video';
    const summary = currentAnalysis.video_overview?.summary || '';
    const shareUrl = getShareableDossierUrl();
    const text = `🎬 ${title}\n\n✦ AI Executive Intelligence Takeaways:\n${summary}\n\n🔗 View full interactive dossier: ${shareUrl}\nAnalyzed with LensYou Executive Video Intelligence & Learning Engine.`;
    copyWithFeedback(text, btn, 'Executive intelligence & dossier link copied to clipboard!');
}

function handleSharedBannerAnalyze() {
    if (window.history && window.history.pushState) {
        window.history.pushState({}, '', '/');
    }
    showScreen('landing');
    const input = document.getElementById('youtubeUrl');
    if (input) {
        input.value = '';
        input.focus();
    }
    const quickInput = document.getElementById('quickYoutubeUrl');
    if (quickInput) {
        quickInput.value = '';
    }
    const navCenter = document.getElementById('navCenterZone');
    if (navCenter) navCenter.classList.remove('hidden');
    window.scrollTo({ top: 0, behavior: 'smooth' });
}

function dismissSharedBanner() {
    const banner = document.getElementById('sharedDossierBanner');
    if (banner) banner.style.display = 'none';
}

async function checkDossierUrlOnLoad() {
    const path = window.location.pathname || '';
    const match = path.match(/^\/v\/([a-zA-Z0-9_-]+)/);
    if (!match) return;

    const banner = document.getElementById('sharedDossierBanner');
    if (banner) banner.style.display = 'flex';

    const videoId = match[1];
    const urlParams = new URLSearchParams(window.location.search);
    const shareToken = urlParams.get('token') || '';
    const tokenQs = shareToken ? `?token=${encodeURIComponent(shareToken)}` : '';

    hideErrors();
    showScreen('loading');
    startElapsedTimer();
    updatePipelineStageUI(9, 'Loading intelligence dossier');

    try {
        const res = await fetch(`/api/dossier/${encodeURIComponent(videoId)}${tokenQs}`);
        if (res.ok) {
            const data = await res.json();
            const analysis = data.analysis || data.result || (data.found ? data.data : data);
            if (analysis && (analysis.video_overview || analysis._meta)) {
                stopElapsedTimer();
                currentAnalysis = analysis;
                saveToHistory(analysis);
                renderDashboard(analysis);
                showScreen('dashboard');
                showToast('✓ Loaded intelligence dossier!', 'success');
                return;
            }
        }
        if (res.status === 403) {
            stopElapsedTimer();
            showToast('🔒 This dossier is private or the share link was revoked.', 'error');
            showScreen('landing');
            return;
        }
        // Fallback: If not cached yet in database, start analysis pipeline
        stopElapsedTimer();
        showToast('Dossier not cached yet. Generating analysis now...', 'info');
        startAnalysis(`https://www.youtube.com/watch?v=${videoId}`);
    } catch (e) {
        stopElapsedTimer();
        showToast('❌ Failed to load dossier: ' + e.message, 'error');
        showScreen('landing');
    }
}

function copyWithFeedback(text, btn, successMsg = 'Copied to clipboard!') {
    const onCopied = () => {
        showToast('✓ ' + successMsg, 'success');
        if (btn) {
            const originalHtml = btn.innerHTML;
            btn.innerHTML = '<span>✓</span> Copied!';
            btn.classList.add('copied');
            setTimeout(() => {
                btn.innerHTML = originalHtml;
                btn.classList.remove('copied');
            }, 1400);
        }
    };

    if (!navigator.clipboard) {
        fallbackCopyText(text);
        onCopied();
        return;
    }
    navigator.clipboard.writeText(text).then(onCopied).catch(() => {
        fallbackCopyText(text);
        onCopied();
    });
}

function fallbackCopyText(text) {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.top = '0';
    ta.style.left = '0';
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    try { document.execCommand('copy'); } catch (e) {}
    document.body.removeChild(ta);
}

let toastTimer = null;
function showToast(msg, type = 'info') {
    const toast = document.getElementById('toastNotification');
    if (!toast) return;

    let icon = '✦';
    let borderColor = '#8B7CFF';
    if (type === 'success' || msg.includes('✓')) {
        icon = '✓';
        borderColor = '#22C55E';
    } else if (type === 'error' || msg.includes('❌')) {
        icon = '✕';
        borderColor = '#EF4444';
    } else if (type === 'warning' || msg.includes('⚠')) {
        icon = '⚠';
        borderColor = '#F59E0B';
    }

    const cleanMsg = msg.replace(/^[✓✕❌⚠✦]\s*/, '');
    toast.style.borderLeft = `3px solid ${borderColor}`;
    toast.innerHTML = `<span style="color:${borderColor}; font-weight:700;">${icon}</span> <span>${escapeHtml(cleanMsg)}</span>`;
    toast.style.display = 'flex';

    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
        toast.style.display = 'none';
    }, 3200);
}

// ===== Utility Helpers =====
function escapeHtml(str) {
    if (!str) return '';
    return String(str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

function escapeJsString(str) {
    if (!str) return '';
    return String(str)
        .replace(/\\/g, '\\\\')
        .replace(/'/g, "\\'")
        .replace(/"/g, '\\"')
        .replace(/\n/g, '\\n')
        .replace(/\r/g, '');
}

function escapeRegex(str) {
    return str.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function parseTimestampToSeconds(timeStr) {
    if (!timeStr) return 0;
    const parts = timeStr.trim().split(':').map(Number);
    if (parts.some(isNaN)) return 0;
    if (parts.length === 3) {
        return parts[0] * 3600 + parts[1] * 60 + parts[2];
    } else if (parts.length === 2) {
        return parts[0] * 60 + parts[1];
    }
    return 0;
}

function formatSeconds(seconds) {
    seconds = Math.floor(seconds || 0);
    const h = Math.floor(seconds / 3600);
    const m = Math.floor((seconds % 3600) / 60);
    const s = seconds % 60;
    if (h > 0) {
        return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
    }
    return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

// ===== Phase 3: Usage Counter & Supporter Banner =====
async function updateUsageCounter() {
    try {
        const res = await fetch('/api/usage-stats');
        if (res.ok) {
            const data = await res.json();
            const countEl = document.getElementById('usageCount');
            if (countEl && typeof data.total_analyses === 'number') {
                countEl.textContent = data.total_analyses;
            }
        }
    } catch (e) {
        // Silently ignore usage counter fetch failure
    }
}

function closeSupporterBanner() {
    const banner = document.getElementById('supporterSection');
    if (banner) banner.style.display = 'none';
    try {
        sessionStorage.setItem('supporter_dismissed', '1');
    } catch (e) {}
}

// ===== Auth & Quota State =====
async function loadUserState() {
    try {
        const prevUserId = currentUser?.id || null;
        const res = await fetch('/api/me');
        if (!res.ok) return;
        const data = await res.json();
        currentUser = data.user || null;
        const nextUserId = currentUser?.id || null;
        if (prevUserId && prevUserId !== nextUserId) {
            clearUserLocalHistory(true);
        }
        const quota = data.quota || data.quota_info || (data.user && data.user.quota_info);
        updateAuthUI(currentUser);
        updateQuotaUI(quota);
    } catch (e) {
        console.warn('loadUserState fetch error:', e);
    }
}

function updateAuthUI(user) {
    const panel = document.getElementById('userInfoPanel');
    const navSlot = document.getElementById('navUserSlot');

    if (user && user.email) {
        const initial = (user.name || user.email || 'U')[0].toUpperCase();
        const planBadge = user.is_owner
            ? 'Owner'
            : (user.plan === 'pro120' ? 'Pro 120' : (user.plan === 'pack50' ? '50 Credits' : (user.plan === 'pack10' ? '10 Credits' : 'Free')));

        if (panel) {
            panel.innerHTML = `
                <div style="display:flex; align-items:center; gap:8px; width:100%; justify-content:space-between;">
                    <div style="display:flex; align-items:center; gap:8px; min-width:0;">
                        ${user.avatar_url 
                            ? `<img src="${escapeHtml(user.avatar_url)}" style="width:28px; height:28px; border-radius:50%; object-fit:cover; border:1px solid var(--border);" alt="avatar">`
                            : `<div style="width:28px; height:28px; border-radius:50%; background:var(--purple-primary); display:flex; align-items:center; justify-content:center; font-size:12px; font-weight:700; color:#fff;">${initial}</div>`
                        }
                        <div style="min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">
                            <div style="font-size:12px; font-weight:600; color:var(--text-primary); text-overflow:ellipsis; overflow:hidden;">${escapeHtml(user.name || user.email)}</div>
                            <div style="font-size:10px; color:var(--text-muted); text-transform:uppercase;">${escapeHtml(planBadge)}</div>
                        </div>
                    </div>
                    <a href="/auth/logout" onclick="clearUserLocalHistory(true)" style="font-size:11px; color:var(--text-muted); text-decoration:none; padding:4px 6px; border-radius:4px; border:1px solid var(--border);" title="Log out">⎋</a>
                </div>
            `;
        }

        if (navSlot) {
            navSlot.innerHTML = `
                <div style="display:flex; align-items:center; gap:8px;">
                    ${user.avatar_url 
                        ? `<img src="${escapeHtml(user.avatar_url)}" style="width:26px; height:26px; border-radius:50%; object-fit:cover; border:1px solid var(--border);">`
                        : `<span style="width:26px; height:26px; border-radius:50%; background:var(--purple-primary); display:inline-flex; align-items:center; justify-content:center; font-size:11px; font-weight:700; color:#fff;">${initial}</span>`
                    }
                    <span style="font-size:10px; padding:2px 6px; background:rgba(255,255,255,0.08); color:var(--text-secondary); border-radius:4px; font-weight:600;">${escapeHtml(planBadge)}</span>
                    ${user.is_owner ? `<a href="/admin" class="action-btn" style="text-decoration:none; padding:2px 6px; font-size:11px; color:var(--text-main); background:rgba(255,255,255,0.06); border:1px solid var(--border); font-weight:600;">Owner</a>` : ''}
                    <a href="/auth/logout" onclick="clearUserLocalHistory(true)" class="action-btn" style="text-decoration:none; padding:2px 6px; font-size:11px;" title="Sign out">⎋</a>
                </div>
            `;
        }
    } else {
        if (panel) {
            panel.innerHTML = `<button class="login-btn" onclick="openAuthModal('Sign in to access more features')">Sign in</button>`;
        }
        if (navSlot) {
            navSlot.innerHTML = `<button class="action-btn" onclick="openAuthModal('Sign in to save history and unlock features')">Sign In</button>`;
        }
    }
}

let currentPricingRegion = 'inr';

function detectUserRegion() {
    try {
        const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || '';
        const lang = navigator.language || '';
        if (tz.includes('Calcutta') || tz.includes('Kolkata') || lang === 'en-IN' || lang.endsWith('-IN')) {
            return 'inr';
        }
        return 'usd';
    } catch (e) {
        return 'inr';
    }
}

function setPricingRegion(region) {
    currentPricingRegion = region;
    try {
        localStorage.setItem('lensyou_region', region);
    } catch (e) {}

    const btnInr = document.getElementById('toggleRegionInr');
    const btnUsd = document.getElementById('toggleRegionUsd');
    
    if (region === 'usd') {
        if (btnInr) {
            btnInr.style.background = 'transparent';
            btnInr.style.color = 'var(--text-secondary)';
            btnInr.classList.remove('active');
        }
        if (btnUsd) {
            btnUsd.style.background = 'var(--accent-primary)';
            btnUsd.style.color = '#FFFFFF';
            btnUsd.classList.add('active');
        }
        document.querySelectorAll('.plan-price-pack10').forEach(el => el.textContent = '$2.99');
        document.querySelectorAll('.plan-price-pack50').forEach(el => el.textContent = '$3.99');
        document.querySelectorAll('.plan-price-pro120').forEach(el => el.textContent = '$4.99');
        
        document.querySelectorAll('.plan-btn-pack10').forEach(el => el.textContent = 'Buy 10 Credits ($2.99)');
        document.querySelectorAll('.plan-btn-pack50').forEach(el => el.textContent = 'Buy 50 Credits ($3.99)');
        document.querySelectorAll('.plan-btn-pro120').forEach(el => el.textContent = 'Pro 120 Credit Pack ($4.99)');
        
        const noteEl = document.getElementById('pricingPaymentMethodNote');
        if (noteEl) noteEl.innerHTML = '💳 <strong>International Checkout:</strong> Powered by Buy Me a Coffee &amp; Stripe. Accepts Global Credit Cards, Apple Pay, and Google Pay.';
    } else {
        if (btnInr) {
            btnInr.style.background = 'var(--accent-primary)';
            btnInr.style.color = '#FFFFFF';
            btnInr.classList.add('active');
        }
        if (btnUsd) {
            btnUsd.style.background = 'transparent';
            btnUsd.style.color = 'var(--text-secondary)';
            btnUsd.classList.remove('active');
        }
        document.querySelectorAll('.plan-price-pack10').forEach(el => el.textContent = '₹50');
        document.querySelectorAll('.plan-price-pack50').forEach(el => el.textContent = '₹70');
        document.querySelectorAll('.plan-price-pro120').forEach(el => el.textContent = '₹99');
        
        document.querySelectorAll('.plan-btn-pack10').forEach(el => el.textContent = 'Buy 10 Credits (₹50)');
        document.querySelectorAll('.plan-btn-pack50').forEach(el => el.textContent = 'Buy 50 Credits (₹70)');
        document.querySelectorAll('.plan-btn-pro120').forEach(el => el.textContent = 'Pro 120 Credit Pack (₹99)');
        
        const noteEl = document.getElementById('pricingPaymentMethodNote');
        if (noteEl) noteEl.innerHTML = '⚡ <strong>Domestic India Checkout:</strong> Instant activation via UPI (GPay, PhonePe, Paytm) &amp; Razorpay.';
    }
}

async function fetchRetentionNotification() {
    try {
        const res = await fetch('/api/notifications/retention');
        if (!res.ok) return;
        const data = await res.json();
        const banner = document.getElementById('retentionNotificationBanner');
        if (!banner) return;

        const notifs = data.notifications || [];
        if (notifs.length > 0) {
            const n = notifs[0];
            const iconEl = document.getElementById('retentionIcon');
            const titleEl = document.getElementById('retentionTitle');
            const msgEl = document.getElementById('retentionMessage');
            const linkEl = document.getElementById('retentionActionLink');

            if (n.type === 'spaced_repetition') {
                if (iconEl) iconEl.textContent = '🧠';
                if (linkEl) linkEl.textContent = 'Review Flashcard Decks →';
            } else {
                if (iconEl) iconEl.textContent = '🔥';
                if (linkEl) linkEl.textContent = 'Explore Podcasts →';
            }

            if (titleEl) titleEl.textContent = n.title;
            if (msgEl) msgEl.textContent = n.message;
            if (linkEl) {
                linkEl.href = n.link || '#';
                linkEl.onclick = (e) => {
                    if (n.id && n.id !== 'weekly_digest_auto' && n.id !== 'trending_podcasts_guest') {
                        fetch(`/api/notifications/mark-read/${n.id}`, { method: 'POST' }).catch(() => {});
                    }
                };
            }
            banner.style.display = 'flex';
        } else {
            banner.style.display = 'none';
        }
    } catch (e) {}
}

function dismissRetentionBanner() {
    const banner = document.getElementById('retentionNotificationBanner');
    if (banner) banner.style.display = 'none';
}

async function initiatePlanPurchase(plan) {
    if (!currentUser) {
        openAuthModal('Please sign in with Google first to upgrade your account.');
        return;
    }
    const currency = (currentPricingRegion === 'usd') ? 'USD' : 'INR';
    const amount = (currency === 'USD')
        ? (plan === 'pack10' ? 2.99 : ((plan === 'pro120' || plan === 'unlimited') ? 4.99 : 3.99))
        : (plan === 'pack10' ? 50 : ((plan === 'pro120' || plan === 'unlimited') ? 99 : 70));

    showToast(`Initiating upgrade for ${plan} (${currency === 'USD' ? '$' + amount : '₹' + amount})...`, 'info');

    if (currency === 'USD') {
        const baseBmc = window.LENSYOU_BMC_URL || 'https://www.buymeacoffee.com/lensyou';
        const userIdentifier = currentUser.email || currentUser.id || 'Learner';
        const bmcUrl = `${baseBmc}?note=${encodeURIComponent(`LensYou ${plan} (${userIdentifier})`)}&price=${amount}`;
        window.open(bmcUrl, '_blank');
        showToast('Opened international checkout (Buy Me a Coffee / Stripe). Supports Apple Pay, Google Pay & Credit Cards.', 'info');
    }

    try {
        const res = await fetch('/api/payment/verify', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                plan: plan,
                provider: currency === 'USD' ? 'stripe' : 'razorpay',
                currency: currency,
                amount: amount
            })
        });
        const data = await res.json();
        if (data.success) {
            showToast(`✓ ${data.message || 'Upgraded successfully!'}`, 'success');
            closeUpgradeModal();
            await loadUserState();
        } else {
            showToast(data.error || 'Payment failed', 'error');
        }
    } catch (e) {
        showToast('Payment processing error: ' + e.message, 'error');
    }
}

function checkCookieConsent() {
    try {
        if (!localStorage.getItem('videolens_cookie_consent')) {
            const banner = document.getElementById('cookieConsentBanner');
            if (banner) banner.style.display = 'flex';
        }
    } catch (e) {}
}

function acceptCookieConsent() {
    try {
        localStorage.setItem('videolens_cookie_consent', 'accepted');
        const banner = document.getElementById('cookieConsentBanner');
        if (banner) banner.style.display = 'none';
        showToast('✓ Privacy preferences saved.', 'success');
    } catch (e) {}
}

function updateQuotaUI(quota) {
    if (!quota) return;
    const usedEl = document.getElementById('quotaUsed');
    const totalEl = document.getElementById('quotaTotal');
    const fillEl = document.getElementById('quotaFill');

    // Display ∞ ONLY for platform owner; non-owner accounts always have finite credits
    const isOwnerBypass = Boolean(quota.is_owner);
    const finiteLimit = (typeof quota.limit === 'number' && quota.limit > 0) ? quota.limit : 120;
    const displayLimit = isOwnerBypass ? '∞' : finiteLimit;

    if (usedEl) usedEl.textContent = quota.used || 0;
    if (totalEl) totalEl.textContent = displayLimit;
    if (fillEl) {
        if (isOwnerBypass) {
            fillEl.style.width = '100%';
            fillEl.style.background = 'var(--gradient-cta)';
        } else {
            const pct = Math.min(100, Math.round(((quota.used || 0) / Math.max(1, finiteLimit)) * 100));
            fillEl.style.width = pct + '%';
            if (pct >= 100) fillEl.style.background = 'var(--error)';
            else fillEl.style.background = 'var(--purple-primary)';
        }
    }
}

function openAuthModal(reason = '') {
    const modal = document.getElementById('authModal');
    const reasonEl = document.getElementById('authModalReason');
    if (modal) modal.classList.add('open');
    if (reasonEl && reason) reasonEl.textContent = reason;
}

function closeAuthModal() {
    const modal = document.getElementById('authModal');
    if (modal) modal.classList.remove('open');
}

function openUpgradeModal(quota) {
    const modal = document.getElementById('upgradeModal');
    if (modal) modal.classList.add('open');
}

function closeUpgradeModal() {
    const modal = document.getElementById('upgradeModal');
    if (modal) modal.classList.remove('open');
}

function openSupportModal() {
    const modal = document.getElementById('supportModal');
    if (modal) modal.classList.add('open');
}

function closeSupportModal() {
    const modal = document.getElementById('supportModal');
    if (modal) modal.classList.remove('open');
}

async function redeemCode() {
    const input = document.getElementById('redeemCodeInput');
    const code = input ? input.value.trim() : '';
    if (!code) {
        showToast('Please enter a redemption code', 'warning');
        return;
    }
    try {
        const res = await fetch('/api/redeem', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ code })
        });
        const data = await res.json();
        if (data.success) {
            showToast(data.message || 'Code redeemed successfully!', 'success');
            closeUpgradeModal();
            await loadUserState();
        } else {
            showToast(data.message || 'Invalid redemption code', 'error');
        }
    } catch (e) {
        showToast('Redemption failed: ' + e.message, 'error');
    }
}

function toggleSidebar() {
    const sidebar = document.getElementById('sidebar');
    if (!sidebar) return;
    const collapsed = sidebar.classList.toggle('collapsed');
    localStorage.setItem('sidebarCollapsed', collapsed);
}

// Admin portal functions (used by templates/admin.html)
async function loadAdminDashboard() {
    try {
        const [health, stats, users, videos, logs, keys] = await Promise.all([
            fetch('/admin/api/health').then(r => r.json()).catch(() => ({})),
            fetch('/admin/api/stats').then(r => r.json()).catch(() => ({})),
            fetch('/admin/api/users').then(r => r.json()).catch(() => ([])),
            fetch('/admin/api/videos').then(r => r.json()).catch(() => ([])),
            fetch('/admin/api/logs').then(r => r.json()).catch(() => ([])),
            fetch('/admin/api/api-keys').then(r => r.json()).catch(() => ([]))
        ]);
        if (typeof renderAdminOverview === 'function') renderAdminOverview(health, stats);
        if (typeof renderAdminUsers === 'function') renderAdminUsers(users);
        if (typeof renderAdminVideos === 'function') renderAdminVideos(videos);
        if (typeof renderAdminLogs === 'function') renderAdminLogs(logs);
        if (typeof renderAdminApiKeys === 'function') renderAdminApiKeys(keys);
    } catch (e) {
        console.warn('loadAdminDashboard error:', e);
    }
}

async function generateCodes() {
    const plan = document.getElementById('codePlan')?.value || '10';
    const count = document.getElementById('codeCount')?.value || 5;
    try {
        const res = await fetch('/admin/api/generate-codes', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ plan, count })
        });
        const data = await res.json();
        if (typeof displayGeneratedCodes === 'function') displayGeneratedCodes(data.codes);
    } catch (e) {
        showToast('Code generation failed', 'error');
    }
}

// ===== Interactive Evidence Confidence Inspector =====
let activeInspectorItem = null;

function _normalizeConfidencePercent(rawConf) {
    if (rawConf === null || rawConf === undefined || rawConf === '') return null;
    const num = typeof rawConf === 'number' ? rawConf : parseFloat(String(rawConf));
    if (isNaN(num)) return null;
    if (num >= 0 && num <= 1) return Math.round(num * 100);
    if (num > 1 && num <= 100) return Math.round(num);
    return null;
}

function openEvidenceInspector(item) {
    if (!item) return;
    activeInspectorItem = item;
    const modal = document.getElementById('evidenceInspectorModal');
    if (!modal) return;

    const statusEl = document.getElementById('inspStatusBadge');
    const confEl = document.getElementById('inspConfidenceBadge');
    const tierEl = document.getElementById('inspTierBadge');
    const titleEl = document.getElementById('inspTitle');
    const transcriptEl = document.getElementById('inspTranscriptText');
    const timestampBtn = document.getElementById('inspTimestampBtn');
    const timestampText = document.getElementById('inspTimestampText');
    const speakerEl = document.getElementById('inspSpeakerText');
    const interpEl = document.getElementById('inspInterpretationText');
    const boundaryEl = document.getElementById('inspBoundaryScore');
    const fidelityEl = document.getElementById('inspFidelityScore');
    const attrEl = document.getElementById('inspAttributionScore');

    const statement = item.statement || item.claim || item.title || item.text || 'Extracted statement';
    const timestamp = item.timestamp || 'N/A';
    const sec = item.seconds !== undefined ? item.seconds : parseTimestampToSeconds(timestamp);
    const rawConf = (item.confidence_score !== undefined && item.confidence_score !== null)
        ? item.confidence_score
        : item.confidence;
    const confPct = _normalizeConfidencePercent(rawConf);
    const speaker = item.speaker || currentAnalysis?._meta?.author || 'N/A';
    const excerpt = item.transcript_excerpt || item.source_excerpt || item.quote || item.evidence || '';
    const gStatus = (item.grounding_status || '').toUpperCase();
    const isVerified = gStatus === 'VERIFIED' || (item.verified === true && !item.flagged && !gStatus);
    const isNoTranscript = gStatus === 'UNVERIFIED_NO_TRANSCRIPT';
    const isUngrounded = gStatus === 'UNGROUNDED' || item.verified === false || item.flagged === true;

    if (statusEl) {
        if (isVerified) {
            statusEl.textContent = '✓ VERIFIED';
            statusEl.style.color = '#22c55e';
        } else if (isNoTranscript) {
            statusEl.textContent = '⚠ UNVERIFIED_NO_TRANSCRIPT';
            statusEl.style.color = '#eab308';
        } else if (isUngrounded) {
            statusEl.textContent = '⚠ UNGROUNDED';
            statusEl.style.color = '#ef4444';
        } else {
            statusEl.textContent = '○ UNVERIFIED';
            statusEl.style.color = '#a1a1aa';
        }
    }
    if (confEl) confEl.textContent = confPct !== null ? `${confPct}% Confidence` : 'N/A';
    if (tierEl) tierEl.textContent = item.tier || item.type || 'Evidence';
    if (titleEl) titleEl.textContent = statement.length > 60 ? statement.slice(0, 60) + '...' : statement;
    if (transcriptEl) {
        transcriptEl.textContent = excerpt ? `"${excerpt}"` : 'No matching spoken transcript excerpt available.';
    }
    if (timestampText) timestampText.textContent = timestamp;
    if (timestampBtn) timestampBtn.onclick = () => { jumpToSecond(sec); closeEvidenceInspector(); };
    if (speakerEl) speakerEl.textContent = `Speaker: ${speaker}`;
    if (interpEl) interpEl.textContent = item.explanation || item.significance || item.interpretation || statement;

    if (boundaryEl) boundaryEl.textContent = isVerified ? (confPct !== null ? `${confPct}%` : 'Verified') : (isUngrounded || isNoTranscript ? 'Unverified' : 'N/A');
    if (fidelityEl) fidelityEl.textContent = gStatus || (isVerified ? 'VERIFIED' : 'UNGROUNDED');
    if (attrEl) attrEl.textContent = item.speaker_verified ? 'Verified' : (speaker !== 'N/A' ? 'Attributed' : 'N/A');

    modal.classList.add('active');
}

function closeEvidenceInspector() {
    const modal = document.getElementById('evidenceInspectorModal');
    if (modal) modal.classList.remove('active');
}

function askCopilotAboutInspector() {
    closeEvidenceInspector();
    if (!activeInspectorItem) return;
    const claim = activeInspectorItem.statement || activeInspectorItem.claim || activeInspectorItem.title || '';
    askCopilot(`Please provide an in-depth evidence breakdown and verify statement: "${claim}" with exact quotes and context.`);
}
