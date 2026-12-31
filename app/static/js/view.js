const busyStates = new Set(['permission', 'recording', 'recognizing']);
const stateLabels = {
  idle: 'Готово к записи',
  permission: 'Ожидаем разрешение',
  recording: 'Слушаем музыку',
  recognizing: 'Ищем трек',
  synced: 'Текст синхронизирован',
  plain_only: 'Текст без синхронизации',
  not_found: 'Трек распознан',
  instrumental: 'Без вокала',
  unavailable: 'Текст недоступен',
  error: 'Нужен новый замер',
  ended: 'Трек завершён',
};

export function formatTime(milliseconds) {
  if (!Number.isFinite(milliseconds)) return '—:—';
  const seconds = Math.max(0, Math.floor(milliseconds / 1000));
  return Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0');
}

export class KaraokeView {
  constructor() {
    const ids = [
      'status-text', 'setup-notice', 'setup-title', 'setup-message', 'setup-retry',
      'notice', 'notice-text', 'dismiss-notice', 'welcome', 'listen-button', 'listen-label',
      'capture-panel', 'capture-title', 'capture-detail', 'recording-progress',
      'recording-progress-label', 'cancel-button', 'track-panel', 'track-title',
      'track-artist', 'track-album', 'track-mode', 'track-position', 'track-duration',
      'lyrics-panel', 'lyrics-scroll', 'lyrics-list', 'plain-lyrics', 'lyrics-empty',
      'lyrics-empty-title', 'lyrics-empty-detail', 'playback-hint', 'follow-button',
      'lyrics-caption', 'clock-label', 'control-panel', 'offset-minus', 'offset-plus',
      'offset-value', 'resync-button', 'new-track-button',
    ];
    this.el = Object.fromEntries(ids.map((id) => [id, document.getElementById(id)]));
    this.rows = [];
    this.active = -2;
    this.hasTrack = false;
    this.configured = null;
    this.canSync = false;
    this.following = true;
    this.phase = 'idle';
    this.presentation = 'empty';
    this.reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
    this.captureSymbol = document.querySelector('.capture-symbol');
  }

  setConfiguration(available) {
    this.configured = available;
    const show = available !== true;
    this.el['setup-notice'].hidden = !show;
    this.el['setup-title'].textContent = available === false
      ? 'Распознавание ещё не подключено'
      : 'Не удалось проверить подключение';
    this.el['setup-message'].textContent = available === false
      ? 'Владелец сервиса должен завершить настройку. После этого можно начать запись.'
      : 'Сервер может быть временно недоступен. Повторите проверку или попробуйте начать замер.';
    this.updateControls();
  }

  setPhase(phase) {
    this.phase = phase;
    document.body.dataset.state = phase;
    document.body.classList.toggle('has-track', this.hasTrack);
    this.el['status-text'].textContent = stateLabels[phase] || stateLabels.idle;
    this.el['capture-panel'].hidden = !busyStates.has(phase);
    this.el['listen-label'].textContent = phase === 'error' ? 'Попробовать снова' : 'Слушать';
    const recording = phase === 'recording';
    this.el['recording-progress'].hidden = !recording;
    this.el['recording-progress-label'].hidden = !recording;
    if (phase === 'permission') {
      this.el['capture-title'].textContent = 'Разрешите доступ к микрофону';
      this.el['capture-detail'].textContent = 'Подтвердите запрос браузера. Запись ещё не началась.';
      this.setProgress(0);
    } else if (recording) {
      this.el['capture-title'].textContent = this.hasTrack ? 'Уточняем позицию' : 'Слушаем музыку';
      this.el['capture-detail'].textContent = 'Держите устройство рядом с источником музыки.';
    } else if (phase === 'recognizing') {
      this.el['capture-title'].textContent = 'Определяем трек и ищем текст';
      this.el['capture-detail'].textContent = 'Запись завершена. Микрофон выключен.';
    }
    this.updateControls();
  }

  updateControls() {
    const busy = busyStates.has(this.phase);
    this.el['listen-button'].disabled = busy || this.configured === false;
    this.el['resync-button'].disabled = busy || this.configured === false;
    this.el['offset-minus'].disabled = !this.canSync;
    this.el['offset-plus'].disabled = !this.canSync;
  }

  setProgress(value) {
    const progress = Math.max(0, Math.min(1, Number.isFinite(value) ? value : 0));
    this.el['recording-progress'].value = progress;
    this.el['recording-progress-label'].textContent = (progress * 5).toFixed(1) + ' / 5.0 с';
  }

  setLevel(value) {
    this.captureSymbol.style.setProperty('--level', String(Math.max(0, Math.min(1, Number.isFinite(value) ? value : 0))));
  }

  setNotice(message, tone = 'warning') {
    this.el.notice.hidden = !message;
    this.el.notice.dataset.tone = tone;
    this.el['notice-text'].textContent = message || '';
  }

  showTrack({ data, lines, text, presentation, canSync, modeLabel, emptyTitle, emptyDetail }) {
    this.hasTrack = true;
    this.canSync = canSync;
    this.presentation = presentation;
    this.active = -2;
    this.rows = [];
    this.el.welcome.hidden = true;
    this.el['track-panel'].hidden = false;
    this.el['lyrics-panel'].hidden = false;
    this.el['control-panel'].hidden = false;
    this.el['lyrics-panel'].dataset.presentation = presentation;
    this.el['track-title'].textContent = data.title || 'Неизвестный трек';
    this.el['track-artist'].textContent = data.artist || 'Неизвестный исполнитель';
    this.el['track-album'].hidden = !data.album;
    this.el['track-album'].textContent = typeof data.album === 'string' ? data.album : '';
    this.el['track-mode'].textContent = modeLabel;
    this.el['lyrics-list'].replaceChildren();
    this.el['plain-lyrics'].textContent = '';
    this.el['lyrics-list'].hidden = presentation !== 'synced';
    this.el['plain-lyrics'].hidden = presentation !== 'plain';
    this.el['lyrics-empty'].hidden = presentation !== 'empty';

    if (presentation === 'synced') {
      const fragment = document.createDocumentFragment();
      for (let index = 0; index < lines.length; index += 1) {
        const row = document.createElement('li');
        row.className = 'lyric-line';
        row.dataset.index = String(index);
        row.dataset.empty = String(!lines[index].text.trim());
        row.textContent = lines[index].text || '···';
        if (!lines[index].text.trim()) row.setAttribute('aria-label', 'Музыкальная пауза');
        fragment.append(row);
        this.rows.push(row);
      }
      this.el['lyrics-list'].append(fragment);
    } else if (presentation === 'plain') {
      this.el['plain-lyrics'].textContent = text;
    } else {
      this.el['lyrics-empty-title'].textContent = emptyTitle || 'Текст не найден';
      this.el['lyrics-empty-detail'].textContent = emptyDetail || 'Для этой записи пока нет подходящего текста.';
    }

    this.el['lyrics-scroll'].scrollTop = 0;
    this.setFollowing(true);
    this.el['clock-label'].textContent = canSync ? 'Позиция рассчитана' : 'Без автопрокрутки';
    this.el['playback-hint'].textContent = presentation === 'synced'
      ? 'Следим за музыкой'
      : presentation === 'plain' ? 'Читайте в своём темпе' : 'Трек распознан';
    this.updateControls();
  }

  setActive(index, { center = true, instant = false } = {}) {
    if (index === this.active) return;
    this.active = index;
    this.rows.forEach((row, rowIndex) => {
      const active = rowIndex === index;
      row.classList.toggle('is-active', active);
      row.classList.toggle('is-past', rowIndex < index);
      if (active) row.setAttribute('aria-current', 'true');
      else row.removeAttribute('aria-current');
    });
    if (center && this.following && index >= 0) this.centerActive(instant);
  }

  centerActive(instant = false) {
    const row = this.rows[this.active];
    if (!row || !this.following) return;
    const container = this.el['lyrics-scroll'];
    const target = container.scrollTop + row.getBoundingClientRect().top
      - container.getBoundingClientRect().top - (container.clientHeight - row.offsetHeight) / 2;
    container.scrollTo({
      top: Math.max(0, target),
      behavior: instant || this.reducedMotion.matches ? 'auto' : 'smooth',
    });
  }

  setFollowing(following) {
    this.following = following;
    this.el['follow-button'].hidden = !this.canSync || following;
    this.el['lyrics-caption'].textContent = this.presentation === 'synced'
      ? following ? 'Текст следует за последним замером' : 'Автопрокрутка приостановлена'
      : this.presentation === 'plain' ? 'Для этого текста автоматическая синхронизация недоступна' : 'Можно повторить замер или выбрать новый трек';
  }

  setPlaybackHint(text) {
    if (this.el['playback-hint'].textContent !== text) this.el['playback-hint'].textContent = text;
  }

  setPosition(position, duration) {
    const knownDuration = Number.isFinite(duration) && duration > 0;
    const visiblePosition = knownDuration && Number.isFinite(position) ? Math.min(position, duration) : position;
    const formatted = formatTime(visiblePosition);
    if (this.el['track-position'].textContent !== formatted) this.el['track-position'].textContent = formatted;
    this.el['track-duration'].hidden = !knownDuration;
    this.el['track-duration'].textContent = knownDuration ? formatTime(duration) : '';
  }

  setOffset(value) {
    const formatted = (value > 0 ? '+' : '') + (value / 1000).toFixed(1) + ' s';
    this.el['offset-value'].textContent = formatted;
  }

  reset() {
    this.hasTrack = false;
    this.canSync = false;
    this.rows = [];
    this.active = -2;
    this.following = true;
    this.el.welcome.hidden = false;
    for (const id of ['track-panel', 'lyrics-panel', 'control-panel', 'capture-panel', 'follow-button']) {
      this.el[id].hidden = true;
    }
    this.el['lyrics-list'].replaceChildren();
    this.el['plain-lyrics'].textContent = '';
    this.setNotice(null);
    this.setPosition(null, null);
    this.setOffset(0);
    this.setPhase('idle');
  }
}
