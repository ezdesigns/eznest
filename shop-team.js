'use strict';
// Shared by simple and full workspaces. Invitations never go in URLs or storage.
window.EZNShop = (() => {
  let session, dialog, heading, content, message, done, closeButton;
  let touring = false;
  // Public interest links never attach a shop, job, account or session.
  const waitlistUrl = 'https://output.jeezlabs.io/waitlist?from=eznest-app';
  function waitlistLink(parent, text) {
    const link = node('a', text, parent);
    link.href = waitlistUrl; link.target = '_blank';
    link.rel = 'noopener noreferrer'; link.referrerPolicy = 'no-referrer';
    return link;
  }
  let recoveryTimer = null, recoveryScreen = 0;
  const node = (tag, text, parent) => {
    const item = document.createElement(tag);
    if (text) item.textContent = text;
    if (parent) parent.append(item);
    return item;
  };
  async function request(path, data) {
    let response;
    try {
      response = await fetch(path, data === undefined ? {} : {
        method: 'POST', headers: {'Content-Type': 'application/json', 'X-EZ-Token': session?.token || ''}, body: JSON.stringify(data)
      });
    } catch (error) {
      if (/Failed to fetch|NetworkError|Load failed/i.test(String(error && error.message || error))) {
        throw Error("Can't reach Ez Nest. Check the connection and try again.");
      }
      throw error;
    }
    const result = await response.json();
    if (!response.ok) throw Error(result.error || 'Could not reach your shop. Try again.');
    return result;
  }
  function button(text, action, parent = content, primary = false) {
    const item = node('button', text, parent); item.type = 'button';
    if (primary) item.className = 'primary';
    item.onclick = async () => {
      item.disabled = true; message.textContent = '';
      try { await action(); } catch (error) { message.textContent = error.message; }
      finally { item.disabled = false; }
    };
    return item;
  }
  function input(label, placeholder = '') {
    const box = node('label', label, content), field = node('input', '', box);
    field.maxLength = 80; field.placeholder = placeholder; field.autocomplete = 'off';
    return field;
  }
  function reset(title) {
    clearTimeout(recoveryTimer); recoveryScreen++;
    touring = false; dialog.classList.remove('team-walkthrough');
    closeButton.setAttribute('aria-label', 'Close shop');
    heading.textContent = title; content.replaceChildren(); message.textContent = '';
    closeButton.hidden = !canDismiss();
  }
  function canDismiss() { return session?.localPC || session?.authenticated; }
  function dismiss() {
    if (!canDismiss()) return;
    if (touring) { endTour(); return; }
    if (session.localPC && !session.shopIdentity?.created) {
      try { localStorage.setItem('eznest-shop-welcome-dismissed', '1'); } catch {}
    }
    finish();
  }
  function finish() { dialog.close(); if (done) { done(session); done = null; } }
  function rememberTour() {
    try { localStorage.setItem('eznest-tour-seen', '1'); } catch {}
  }
  function endTour() {
    rememberTour(); touring = false;
    if (done && session.localPC && !session.shopIdentity?.created) welcome();
    else finish();
  }
  function tour() {
    reset('Thanks for downloading'); touring = true; dialog.classList.add('team-walkthrough');
    heading.append(document.createTextNode(' '));
    node('span', 'eznest', heading).className = 'tour-brand';
    closeButton.setAttribute('aria-label', 'Close welcome');
    node('p', 'Nest for free. No account needed.', content);
    const steps = node('ol', '', content); steps.className = 'tour-steps';
    steps.setAttribute('role', 'list');
    const stepIcons = [
      ['Upload your print file', 'onboarding-upload.webp'],
      ['Choose your material', 'onboarding-stickers.webp'],
      ['Nest, review and save', 'onboarding-file.webp']
    ];
    for (const [title, artwork] of stepIcons) {
      const item = node('li', '', steps);
      const icon = node('img', '', item); icon.src = '/' + artwork; icon.alt = ''; icon.width = 36; icon.height = 36;
      node('span', title, item);
    }
    const actions = node('div', '', content); actions.className = 'tour-actions';
    button('Continue', endTour, actions, true).id = 'tour-next';
    node('p', 'If enabled, the public counter receives only your nest total and a random ID. Turn sharing off in Settings.', content).className = 'team-counter-note';
    if (session.localPC) node('p', 'Help improve eznest or share shop capabilities in Settings → Jeez Labs. Both are off until you choose.', content).className = 'team-counter-note';
    const pitch = node('section', '', content); pitch.className = 'tour-output-pitch';
    node('h3', 'Need a print partner? Want more jobs?', pitch);
    node('p', 'Join the OUTPUT waitlist to find help with overflow jobs or get paid to print for other shops.', pitch);
    const link = waitlistLink(pitch, 'I’m in ↗'); link.id = 'tour-output-link';
    link.setAttribute('aria-label', 'I’m in — open the OUTPUT waitlist');
    heading.tabIndex = -1; heading.focus({preventScroll:true}); dialog.scrollTop = 0;
  }
  function showTour() {
    if (!dialog || !canDismiss()) return;
    tour(); if (!dialog.open) dialog.showModal(); heading.focus({preventScroll:true});
  }
  async function updateSession() { session = await request('/api/session'); label(); }
  function label() {
    const shopButton = document.getElementById('shop-team-open');
    const name = session.shopIdentity?.name || 'Your shop';
    shopButton.replaceChildren();
    const icon = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    icon.setAttribute('viewBox', '0 0 24 24'); icon.setAttribute('width', '20'); icon.setAttribute('height', '20'); icon.setAttribute('aria-hidden', 'true');
    const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    path.setAttribute('d', 'M3 10h18l-2-6H5l-2 6Zm1 0v10h16V10M9 20v-6h6v6M3 10c0 3 4.5 3 4.5 0 0 3 4.5 3 4.5 0 0 3 4.5 3 4.5 0 0 3 4.5 3 4.5 0');
    path.setAttribute('fill', 'none'); path.setAttribute('stroke', 'currentColor'); path.setAttribute('stroke-width', '1.6'); path.setAttribute('stroke-linejoin', 'round');
    icon.append(path); shopButton.append(icon); node('span', session.shopIdentity?.name || 'Your shop', shopButton);
    shopButton.title = name;
    shopButton.setAttribute('aria-haspopup', 'dialog');
    shopButton.classList.add('top-button');
  }
  async function created() { await updateSession(); finish(); }
  function welcome() {
    reset('Welcome to Ez Nest');
    node('p', 'Create a shop for your team, or join one with an invite.', content);
    button('Create a shop', () => {
      reset('Create your shop');
      const name = input('Shop name', 'Your shop'); name.id = 'team-shop-name';
      node('p', 'People you invite share this shop’s materials.', content);
      if (session.pinConfigured) node('p', 'People using the old PIN need a new invite.', content);
      button('Create shop', async () => { await request('/api/shop-members/create', {name: name.value}); await created(); }, content, true).id = 'team-create';
      button('Back', welcome); name.focus();
    }, content, true);
    button('Join a shop', joinAddress);
    button('Use this PC for now', dismiss);
  }
  function joinAddress() {
    reset('Join a shop');
    node('p', 'Ask for the shop address. Open it, then enter your invite.', content);
    const address = input('Shop address', 'http://SHOP-PC:8765'); address.id = 'team-address';
    button('Open shop', () => {
      const raw = address.value.trim();
      const url = new URL(raw.includes('://') ? raw : 'http://' + raw);
      const host = url.hostname.toLowerCase();
      const privateIp = /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(host) && /^(\d{1,3}\.){3}\d{1,3}$/.test(host);
      const localName = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.(?:local|lan))?$/.test(host) && host !== 'localhost';
      if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || (!privateIp && !localName) || url.search || url.hash || !['/', '/web', '/web/'].includes(url.pathname)) throw Error('Enter a shop PC name or private network address, without a code or password.');
      if (!url.port) url.port = '8765';
      url.pathname = '/';
      url.search = '?view=simple'; location.assign(url.href);
    }, content, true);
    button('Back', welcome);
  }
  function join() {
    reset('Join ' + (session.shopIdentity?.name || 'your shop'));
    if (session.accessRemoved) node('p', 'This browser’s saved sign-in is no longer valid. You can ask the shop PC to restore access.', content);
    node('p', 'Join once with your invite. This browser will remember your shop.', content);
    const name = input('Your name'); name.id = 'team-member-name'; name.autocomplete = 'name';
    const code = input('Invite code', 'XXXXX-XXXXX-XXXXX-XXXXX'); code.id = 'team-code'; code.spellcheck = false;
    button('Join shop', async () => {
      await request('/api/shop-members/join', {name: name.value, code: code.value}); code.value = '';
      await updateSession();
      if (!session.authenticated) throw Error('Your invite was accepted, but this browser did not keep your sign-in. Allow cookies for this shop, then choose Restore access.');
      finish();
    }, content, true).id = 'team-join';
    button('Already joined? Restore access', recover).id = 'team-recover';
  }
  function recover() {
    reset('Restore your access');
    node('p', 'Ask the shop PC to reconnect you to your existing name and saved job. No new invite needed.', content);
    const name = input('Your name in the shop'); name.id = 'team-recovery-name'; name.autocomplete = 'name';
    button('Request access', async () => {
      const result = await request('/api/shop-members/recover', {name:name.value});
      if (result.state === 'restored') { location.reload(); return; }
      await updateSession();
      if (!session.recoveryState) throw Error('This browser is not keeping your sign-in. Allow cookies for this shop and try again in a regular browser window.');
      waitForRecovery();
    }, content, true).id = 'team-recovery-request';
    button('Back', join);
  }
  function waitForRecovery() {
    reset('Waiting for the shop PC');
    node('p', 'On the shop PC, open ' + (session.shopIdentity?.name || 'Your shop') + ' and restore access under Access requests.', content);
    node('p', 'Keep this tab open. Your saved job will return after approval.', content);
    const generation = recoveryScreen;
    const poll = async () => {
      if (generation !== recoveryScreen) return;
      try {
        const result = await request('/api/shop-members/recovery-status', {});
        if (generation !== recoveryScreen) return;
        if (result.state === 'restored') { location.reload(); return; }
        if (result.state === 'expired' || result.state === 'denied') {
          message.textContent = result.state === 'denied' ? 'The shop PC declined this request.' : 'This request expired after 15 minutes.';
          button('Ask again', recover); return;
        }
        message.textContent = '';
      } catch (error) { if (generation === recoveryScreen) message.textContent = error.message; }
      if (generation === recoveryScreen) recoveryTimer = setTimeout(poll, 3000);
    };
    poll();
    button('Back', join);
  }
  const materialKinds = ['vinyl', 'chrome', 'holographic', 'reflective', 'jersey', 'banner', 'paper', 'other'];
  function canOfferWork() {
    return session.localPC === true && session.shopIdentity?.created && session.outputLink?.canPair === true;
  }
  // This is a one-time, manually reviewed waitlist handoff. Never serialize a
  // material record, shop identity, member list or a session into the link.
  function offerRoll(material, kind) {
    const profile = material?.profile;
    if (!materialKinds.includes(kind) || !['in', 'cm', 'mm'].includes(profile?.unit)) return null;
    const input = Number(profile.width);
    const tenths = profile.unit === 'in' ? input * 10 : input * (profile.unit === 'mm' ? 100 : 1000) / 254;
    if (!Number.isFinite(tenths) || tenths < 1 - 1e-9 || tenths > 3000 + 1e-9) return null;
    // The inventory endpoint already subtracts outstanding reservations.
    const mm = material.availableMm;
    const feet = Number.isFinite(mm) && mm >= 0 ? Math.min(500, Math.floor(mm / 1524) * 5) : null;
    return {kind, width: Math.min(300, Math.floor(tenths + 1e-9) / 10), feet};
  }
  async function offerWork() {
    if (!canOfferWork()) return;
    const screen = recoveryScreen;
    const [inventory, shop] = await Promise.all([request('/api/materials'), request('/api/shop-members')]);
    if (screen !== recoveryScreen || !dialog.open || !canOfferWork()) return;
    reset('Get work through OUTPUT');
    dialog.scrollTop = 0;
    const rolls = inventory.materials || [];
    if (!rolls.length) {
      node('p', 'Add a roll in Inventory to include materials in your waitlist request.', content);
      waitlistLink(content, 'Join without adding rolls ↗');
      button('Back', manage).focus();
      return;
    }
    node('p', 'Join the waitlist for jobs that fit up to three of your rolls. Roll names stay in your shop.', content);
    const list = node('div', '', content);
    const rows = [];
    const add = node('button', '+ Add roll', content); add.type = 'button'; add.onclick = addRow;
    const count = shop.members?.length || 0;
    const band = count === 1 ? '1' : count <= 5 ? '2-5' : count <= 10 ? '6-10' : '11+';
    let team;
    if (count) {
      const label = node('label', '', content); label.className = 'team-offer-check';
      team = node('input', '', label); team.type = 'checkbox';
      node('span', 'Include linked member count (' + band.replace('-', '–') + ')', label);
      team.onchange = preview;
    }
    const summary = node('section', '', content); summary.className = 'team-offer-preview';
    node('h3', 'What OUTPUT will see', summary);
    const details = node('div', '', summary); details.setAttribute('aria-live', 'polite');
    node('p', 'This one-time link may appear in browser history. Review and submit on OUTPUT. No ongoing sync.', content);
    const actions = node('div', '', content); actions.className = 'team-offer-actions';
    button('Back', manage, actions);
    const next = button('Continue to OUTPUT', () => {
      const data = preview();
      if (!data || !canOfferWork()) return;
      const fragment = encodeURIComponent(JSON.stringify(data));
      window.open(waitlistUrl + '#eznest=' + fragment, '_blank', 'noopener,noreferrer');
    }, actions, true);
    waitlistLink(content, 'Join without adding rolls ↗');
    function preview() {
      const selected = new Set(rows.map(row => row.roll.value));
      const chosen = rows.map(row => offerRoll(rolls[row.roll.value], row.category.value));
      const complete = chosen.every(Boolean) && selected.size === rows.length;
      add.hidden = rows.length >= Math.min(rolls.length, 3);
      add.disabled = next.disabled = !complete;
      details.replaceChildren();
      for (const [i, row] of rows.entries()) {
        row.remove.hidden = rows.length < 2;
        row.roll.setAttribute('aria-label', 'Roll ' + (i + 1));
        row.category.setAttribute('aria-label', 'Material type ' + (i + 1));
        row.remove.setAttribute('aria-label', 'Remove roll ' + (i + 1));
        for (const option of row.roll.options) option.disabled = !!option.value && selected.has(option.value) && row.roll.value !== option.value;
        const item = chosen[i];
        if (item) {
          const amount = item.feet === null ? 'Stock unknown' : item.feet ? item.feet + '+ ft free' : 'Under 5 ft free';
          node('div', item.kind[0].toUpperCase() + item.kind.slice(1) + ' · ' + item.width + ' in printable · ' + amount, details);
        } else {
          const invalid = row.roll.value && row.category.value;
          node('div', invalid ? 'Choose a roll with a valid printable width.' : 'Choose a roll and material type.', details);
        }
      }
      const data = {v: 1, rolls: chosen};
      if (team?.checked) {
        data.team = band;
        node('div', 'Linked members · ' + band.replace('-', '–'), details);
      }
      return complete ? data : null;
    }
    function addRow() {
      if (rows.length >= Math.min(rolls.length, 3)) return;
      const group = node('div', '', list); group.className = 'team-offer-row';
      const roll = node('select', '', group), category = node('select', '', group);
      node('option', 'Choose roll', roll).value = '';
      rolls.forEach((entry, i) => { node('option', entry.profile['preset-name'], roll).value = String(i); });
      node('option', 'Material type', category).value = '';
      for (const kind of materialKinds) node('option', kind[0].toUpperCase() + kind.slice(1), category).value = kind;
      roll.onchange = category.onchange = preview;
      const remove = button('×', () => {
        rows.splice(rows.indexOf(row), 1); group.remove(); preview(); rows[0].roll.focus();
      }, group);
      const row = {roll, category, remove};
      rows.push(row);
      preview(); roll.focus();
    }
    addRow();
  }
  async function manage() {
    reset(session.shopIdentity?.name || 'Your shop');
    node('p', 'Everyone in this shop uses the same materials.', content);
    const shop = await request('/api/shop-members');
    if (canOfferWork()) button('Get work through OUTPUT', offerWork).id = 'team-offer-work';
    node('h3', 'People', content);
    if (!shop.members?.length) node('p', 'No one has joined yet.', content);
    for (const member of shop.members || []) {
      const row = node('div', '', content); row.className = 'team-person';
      node('span', member.name, row);
      if (session.localPC) button('Remove access', async () => { await request('/api/shop-members/revoke', {id: member.id}); await manage(); }, row);
    }
    if (session.localPC) {
      node('h3', 'Access requests', content);
      if (!shop.accessRequests?.length) node('p', 'No requests waiting.', content);
      else node('p', 'Confirm the request with the designer, then choose their existing name to restore their saved job.', content);
      for (const access of shop.accessRequests || []) {
        const row = node('section', '', content); row.className = 'team-recovery';
        node('p', access.name + ' · Computer ' + access.source, row);
        const label = node('label', 'Existing shop member', row);
        const choice = node('select', '', label);
        node('option', 'Choose their existing name', choice).value = '';
        for (const person of shop.members || []) node('option', person.name, choice).value = person.id;
        const actions = node('div', '', row); actions.className = 'team-recovery-actions';
        button('Restore access', async () => {
          if (!choice.value) throw Error('Choose their existing name first.');
          await request('/api/shop-members/approve-recovery', {id:access.id, member:choice.value});
          await manage(); message.textContent = 'Approved. Their browser will reconnect automatically.';
        }, actions, true);
        button('Decline', async () => { await request('/api/shop-members/deny-recovery', {id:access.id}); await manage(); }, actions);
      }
      button('Refresh requests', manage).id = 'team-refresh-requests';
      let inviteSlot = null;
      if (session.shopAddress) {
        node('p', 'People open this address:', content);
        node('code', session.shopAddress, content);
        button('Invite someone', async () => {
          const invite = await request('/api/shop-members/invite', {});
          inviteSlot.hidden = false;
          inviteSlot.textContent = invite.code + ' · One use · Expires in 15 minutes';
        }, content, true);
        button('Cancel unused invites', async () => {
          await request('/api/shop-members/cancel-invites', {});
          inviteSlot.hidden = true;
          inviteSlot.textContent = '';
          message.textContent = 'Unused invites cancelled.';
        });
      } else {
        node('p', 'Invites are off until this computer is on the shop network. Turn that on and restart Ez Nest.', content);
      }
      // Keep the invitation in the dialog content before the close control.
      inviteSlot = node('p', '', content);
      inviteSlot.id = 'team-invitation';
      inviteSlot.hidden = true;
    } else {
      node('p', 'Ask the shop computer to invite people.', content);
      button('Log out', async () => { await request('/api/logout', {}); location.reload(); });
    }
  }
  async function open() {
    await updateSession();
    if (!session.localPC && session.shopIdentity?.created && !session.authenticated) {
      if (['pending', 'approved'].includes(session.recoveryState)) waitForRecovery(); else join();
    }
    else if (!session.shopIdentity?.created && session.localPC) welcome();
    else if (!session.shopIdentity?.created) {
      reset('Your shop'); node('p', 'Ask the host to create the shop and send you an invitation.', content);
    }
    else await manage();
    if (!dialog.open) dialog.showModal();
  }
  let pending;
  async function refreshCounter() {
    const counter = document.getElementById('shop-nest-counter');
    if (!counter || document.hidden) return;
    try {
      const stats = await request('/api/nest-counter');
      if (!Number.isSafeInteger(stats.completedNests) || stats.completedNests < 0) throw Error('Invalid count');
      counter.textContent = stats.completedNests.toLocaleString() + ' jobs nested in this shop';
      counter.title = 'Completed layouts since ' + new Date(stats.startedAt).toLocaleDateString() + '. Improvements and saves count once. This does not count printed jobs.';
      counter.hidden = false;
    } catch { counter.hidden = true; }
  }
  function start() {
    if (pending) return pending;
    pending = (async () => {
      session = await request('/api/session');
      dialog = node('dialog', '', document.body); dialog.id = 'shop-team-dialog';
      dialog.setAttribute('aria-labelledby', 'shop-team-title');
      heading = node('h2', '', dialog); heading.id = 'shop-team-title';
      closeButton = node('button', '×', dialog); closeButton.id = 'shop-team-close'; closeButton.type = 'button';
      closeButton.setAttribute('aria-label', 'Close shop'); closeButton.onclick = dismiss;
      content = node('div', '', dialog); message = node('p', '', dialog); message.setAttribute('role', 'status');
      dialog.addEventListener('cancel', event => {
        event.preventDefault(); dismiss();
      });
      let startedOutside = false;
      function outside(event) {
        const r = dialog.getBoundingClientRect();
        return event.target === dialog && (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom);
      }
      dialog.addEventListener('pointerdown', event => { startedOutside = outside(event); });
      dialog.addEventListener('pointercancel', () => { startedOutside = false; });
      dialog.addEventListener('click', event => { if (startedOutside && outside(event)) dismiss(); startedOutside = false; });
      const parent = document.querySelector('.header-tools, .top-actions') || document.querySelector('header');
      button('Your shop', open, parent).id = 'shop-team-open'; label();
      document.getElementById('shop-team-open').classList.add('top-button');
      parent.prepend(document.getElementById('shop-team-open'));
      let dismissed = false;
      try { dismissed = localStorage.getItem('eznest-shop-welcome-dismissed') === '1'; } catch {}
      const visit = new URL(location.href), replay = visit.searchParams.get('tour') === '1';
      if (replay) { visit.searchParams.delete('tour'); history.replaceState(null, '', visit.pathname + visit.search + visit.hash); }
      if ((session.localPC && !session.shopIdentity?.created && !dismissed) || (!session.localPC && session.shopIdentity?.created && !session.authenticated)) {
        const waiting = new Promise(resolve => { done = resolve; });
        let seen = false;
        try { seen = localStorage.getItem('eznest-tour-seen') === '1'; } catch {}
        await window.EZNStartup?.reveal();
        if (session.localPC && !seen) showTour(); else await open();
        return waiting;
      }
      if (replay) { await window.EZNStartup?.reveal(); showTour(); }
      return session;
    })();
    pending.then(() => { refreshCounter(); setInterval(refreshCounter, 10000); });
    return pending;
  }
  return {start, showTour, waitlistUrl};
})();
