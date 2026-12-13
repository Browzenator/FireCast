'use strict';
// The PC page loads console.js first. Keep provider state out of the Silk session.
(() => {
  const $text = (id, value) => { $(id).textContent = value; };
  const show = (id, visible) => { $(id).hidden = !visible; };
  const plex = (op, data) => api('plex/' + op, data);
  const dialog = $('plexLibrary');
  const client = $('client'), section = $('section');
  let inPlex = false, busy = false, generation = 0, page = 0, search = '';
  let queue = [];
  const playerName = () => client.value ? client.selectedOptions[0].text : '';
  const notify = text => $text(dialog.open ? 'libraryMsg' : 'plexNotice', text);
  const button = (title, label, fn, accent = false) => {
    const el = document.createElement('button');
    el.title = title;
    el.setAttribute('aria-label', title);
    el.textContent = label;
    el.onclick = fn;
    el.className = 'tiny' + (accent ? ' emphasis' : '');
    return el;
  };
  function entry(title, details, ...buttons) {
    const row = document.createElement('div');
    row.className = 'entry';
    const name = document.createElement('span');
    const label = document.createElement('b');
    label.textContent = title;
    name.append(label);
    if (details) {
      const small = document.createElement('small');
      small.textContent = details;
      name.append(small);
    }
    row.append(name, ...buttons);
    return row;
  }
  for (const close of $all('[data-close]')) close.onclick = () => close.closest('dialog').close();

  async function folders(action, id) {
    $('addFolder').disabled = true;
    $text('folderMsg', '');
    try {
      if (action) {
        const result = await api('folder/' + action, {id});
        if (result) {
          $text('folderMsg', 'Updating videos…');
          await scan();
          $text('folderMsg', action === 'add' ? 'Folder saved.' : 'Folder forgotten.');
        }
      }
      const rows = await api('folders');
      $('folderList').replaceChildren(...rows.map(item => entry(item.name, item.path,
        button('Forget ' + item.name, 'Forget', () => folders('remove', item.id)))));
      if (!rows.length && !action) $text('folderMsg', 'No extra folders yet.');
    } catch (e) {
      $text('folderMsg', e.message);
    } finally {
      $('addFolder').disabled = false;
    }
  }
  $('folders').onclick = () => { $('locations').showModal(); folders(); };
  $('addFolder').onclick = () => folders('add');

  function updateActions() {
    const linked = !$('plexReady').hidden;
    const canPlay = linked && !!client.value;
    $('plexCast').disabled = busy || !canPlay || !section.value || !state.active;
    $('browse').disabled = busy || !section.value;
    $('sendQueue').disabled = busy || !queue.length || !canPlay;
    $('authorize').disabled = $('discover').disabled = busy;
    section.disabled = busy || !section.value;
    client.disabled = busy || !client.options.length || !client.options[0].value && client.options.length === 1;
    show('plexRemote', canPlay);
    $text('plexTarget', canPlay ? playerName() : 'Plex playback');
    $text('queuePlayer', canPlay ? playerName() : 'Choose a player in the Plex panel to send the queue.');
  }
  document.addEventListener('firecast-selection', updateActions);

  // Serialize operations so a change of player never redirects an in-flight action.
  function task(fn) {
    return async () => {
      if (busy) return;
      busy = true;
      updateActions();
      try { await fn(); }
      catch (e) { notify(e.message); }
      finally { busy = false; updateActions(); }
    };
  }
  function reset() {
    generation++;
    show('plexReady', false);
    show('authorize', false);
    show('installPlex', false);
    show('unlink', false);
    show('signin', false);
    $('signin').removeAttribute('href');
    section.replaceChildren();
    client.replaceChildren();
    $('results').replaceChildren();
    $('queue').replaceChildren();
    $('query').value = '';
    queue = [];
    $text('plexTitle', 'Connect Plex');
    updateActions();
  }
  function options(el, rows, empty, choose) {
    const previous = el.value;
    el.replaceChildren(...rows.map(row => new Option(row.name, row.id)));
    if (choose || !rows.length) el.prepend(new Option(rows.length ? 'Choose a player' : empty, ''));
    if (previous && rows.some(row => row.id === previous)) el.value = previous;
    else el.selectedIndex = 0;
  }
  async function discover() {
    show('signin', false);
    $('signin').removeAttribute('href');
    show('authorize', false);
    show('unlink', true);
    show('plexReady', false);
    notify('Looking for libraries and players…');
    const result = await plex('discover');
    $text('plexTitle', result.name || 'Plex');
    options(client, result.clients, 'No players found', true);
    options(section, result.sections, 'No video libraries', false);
    show('plexReady', true);
    notify(!section.value ? 'Add your video folder to a Plex library, then refresh here.' :
      !result.clients.length ? 'Open Plex on Fire TV, then refresh the players here.' :
      client.value ? 'Choose a local file or browse your Plex library.' : 'Select your TV by name to start playback.');
  }
  async function check() {
    notify('Checking this PC for Plex Media Server…');
    const result = await plex('status');
    show('installPlex', !result.available);
    show('unlink', result.connected || result.pending);
    show('plexReady', false);
    show('authorize', result.available && !result.connected);
    if (!result.available) {
      notify('Install or start Plex Media Server on this PC, add your video folder, then click refresh. Open the Plex app on your Fire TV.');
    } else if (result.connected) {
      await discover();
    } else {
      notify('Sign in on Plex’s website. FireCast forgets this link when you disconnect or quit.');
    }
  }
  async function pollPlex(stamp) {
    while (stamp === generation && !state.quitting) {
      await wait(2000);
      if (stamp !== generation || state.quitting) return;
      if (busy) continue;
      try {
        const result = await plex('poll');
        if (stamp !== generation) return;
        if (result.connected) {
          await task(discover)();
          return;
        }
        if (!result.pending) {
          reset();
          show('authorize', true);
          return notify('Plex sign-in expired. Sign in again to continue.');
        }
      } catch (e) {
        if (stamp === generation) {
          show('authorize', true);
          notify(e.message);
        }
        return;
      }
    }
  }
  $('authorize').onclick = task(async () => {
    notify('Opening Plex sign-in…');
    const result = await plex('start');
    const url = new URL(result.url);
    if (url.origin !== 'https://app.plex.tv' || url.pathname !== '/auth') throw Error('Unexpected sign-in address.');
    $('signin').href = url.href;
    show('authorize', false);
    show('signin', true);
    show('unlink', true);
    notify('Finish sign-in on Plex. If a tab didn’t open, use the link below.');
    $('signin').click();
    pollPlex(++generation);
  });
  $('unlink').onclick = task(async () => {
    generation++;
    await plex('disconnect');
    reset();
    await check();
  });
  $('discover').onclick = task(check);

  function mode(usePlex) {
    if (inPlex === usePlex) return;
    if (state.converting || busy) return toast('Wait for the current action to finish first.');
    inPlex = usePlex;
    $('silkMode').setAttribute('aria-pressed', String(!inPlex));
    $('plexMode').setAttribute('aria-pressed', String(inPlex));
    show('silkPanel', !inPlex);
    show('plexPanel', inPlex);
    show('plexOutput', inPlex);
    show('formatHint', !inPlex);
    document.querySelector('.left .output').hidden = inPlex;
    if (inPlex) task(check)();
  }
  $('silkMode').onclick = () => mode(false);
  $('plexMode').onclick = () => mode(true);
  client.onchange = () => {
    updateActions();
    notify(client.value ? 'Choose a local file or browse your Plex library.' : 'Choose your TV by name.');
  };
  section.onchange = () => { $('query').value = ''; updateActions(); };

  async function play(items) {
    if (!client.value) throw Error('Choose a player in the Plex panel first.');
    notify('Sending to ' + playerName() + '…');
    await plex('play', {client:client.value, keys:items.map(item => item.key)});
    video.pause();
    if (dialog.open) dialog.close();
    notify('Sent ' + (items.length === 1 ? items[0].title : items.length + ' videos') + ' to ' + playerName() + '.');
  }
  $('plexCast').onclick = task(async () => {
    const selected = state.active;
    notify('Matching this file in Plex…');
    const item = await plex('match', {section:section.value, id:selected.id});
    if (selected !== state.active) return notify('Selection changed. Press Play on Plex to send the new video.');
    await play([item]);
  });
  for (const el of $all('[data-cmd]')) {
    el.onclick = task(async () => {
      await plex('control', {client:client.value, action:el.dataset.cmd});
      notify('Sent ' + el.dataset.cmd + ' to ' + playerName() + '.');
    });
  }
  function drawQueue() {
    $text('queueTitle', 'Queue · ' + queue.length);
    const rows = queue.map((item, i) => {
      const move = delta => {
        if (busy) return;
        queue.splice(i, 1);
        if (delta) queue.splice(i + delta, 0, item);
        drawQueue();
      };
      const up = button('Move ' + item.title + ' up', '↑', () => move(-1));
      const down = button('Move ' + item.title + ' down', '↓', () => move(1));
      up.disabled = !i;
      down.disabled = i === queue.length - 1;
      return entry((i + 1) + '. ' + item.title, '', up, down, button('Remove ' + item.title, '×', () => move(0)));
    });
    $('queue').replaceChildren(...rows);
    if (!rows.length) $('queue').append(Object.assign(document.createElement('p'), {textContent:'Add videos from the library, then use the arrows to put them in order.'}));
    updateActions();
  }
  function enqueue(item) {
    if (busy) return;
    if (queue.length >= 100) return notify('A Plex queue can hold up to 100 videos here.');
    queue.push(item);
    drawQueue();
    notify('Added ' + item.title + '.');
  }
  async function listPage(offset, query) {
    notify('Loading videos…');
    const listing = await plex('browse', {section:section.value, query, offset});
    page = offset;
    search = query;
    const rows = listing.items.map(item => entry(item.title,
      [item.resolution, item.seconds ? clock(item.seconds) : ''].filter(Boolean).join(' · '),
      button('Play ' + item.title, 'Play', task(() => play([item])), true),
      button('Queue ' + item.title, '+ Queue', () => enqueue(item))));
    $('results').replaceChildren(...rows);
    $('results').scrollTop = 0;
    $('backPage').disabled = !page;
    $('nextPage').disabled = !listing.more;
    $text('pageNumber', 'Page ' + (page / 50 + 1));
    notify(rows.length ? '' : 'No videos found. Change your search or scan the library.');
  }
  $('browse').onclick = task(async () => {
    $text('sectionName', section.selectedOptions[0].text);
    $('results').replaceChildren();
    $('backPage').disabled = $('nextPage').disabled = true;
    $text('pageNumber', '');
    drawQueue();
    dialog.showModal();
    await listPage(0, $('query').value.trim());
  });
  $('findPlex').onclick = task(() => listPage(0, $('query').value.trim()));
  $('query').maxLength = 256;
  $('query').onkeydown = e => { if (e.key === 'Enter') $('findPlex').click(); };
  $('backPage').onclick = task(() => listPage(page - 50, search));
  $('nextPage').onclick = task(() => listPage(page + 50, search));
  $('rescan').onclick = task(async () => {
    await plex('refresh', {section:section.value});
    notify('Scan requested. Allow Plex time to index new videos, then click Search.');
  });
  $('clearQueue').onclick = () => { if (!busy) { queue = []; drawQueue(); notify(''); } };
  $('sendQueue').onclick = task(() => play(queue));
})();
