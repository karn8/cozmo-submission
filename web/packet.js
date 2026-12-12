const claim = (() => {
  const status = document.querySelector('#packet-status');
  const details = document.querySelector('#packet-details');
  const read = document.querySelector('#read-summary');
  const voiceStatus = document.querySelector('#summary-status');
  const prices = document.querySelector('#price-items');
  const compare = document.querySelector('#compare-books');
  const comparisonDetails = document.querySelector('#book-comparison');
  const totals = document.querySelector('#claim-totals');
  const reviewDetails = document.querySelector('#packet-review');
  const queue = document.querySelector('#review-queue');
  const coverage = document.querySelector('#price-coverage');
  const quotationRoomItems = document.querySelector('#quotation-room-items');
  const quotationBooks = document.querySelector('#quotation-books');
  const quotationCoverage = document.querySelector('#quotation-coverage');
  const quotationSubtotal = document.querySelector('#quotation-subtotal');
  const quotationTotal = document.querySelector('#quotation-total');
  const quotationResults = document.querySelector('#quotation-results');
  const quotationUnidentified = document.querySelector('#quotation-unidentified');
  const reviewUnidentified = document.querySelector('#review-unidentified');
  const priceActivity = document.querySelector('#price-activity');
  const priceSpinner = document.querySelector('#price-spinner');
  const priceLabel = document.querySelector('#price-label');
  const priceMessage = document.querySelector('#price-message');
  const comparisonNote = document.querySelector('#comparison-note');
  const autoPrice = document.querySelector('#auto-price');
  let claimView;
  let version = 0;
  let playback;
  let captureAudio;

  function stopSummary(message = '') {
    const current = playback;
    playback = undefined;
    current?.request.abort();
    if (current) current.audio.close().catch(() => {});
    read.textContent = 'Hear summary';
    voiceStatus.textContent = message;
  }

  async function speak(audio) {
    const current = { audio, request: new AbortController() };
    playback = current;
    read.textContent = 'Stop summary';
    voiceStatus.textContent = 'Preparing Cozmo’s voice summary…';
    try {
      await audio.resume();
      const { id, showPrices } = claimView;
      const response = await fetch(`/api/sweeps/${id}/summary-audio?include_pricing=${showPrices}`, {
        method: 'POST', signal: current.request.signal,
      });
      if (!response.ok) throw new Error('Voice summary unavailable');
      const buffer = await audio.decodeAudioData(await response.arrayBuffer());
      if (playback !== current) return;
      const source = audio.createBufferSource();
      source.buffer = buffer;
      source.connect(audio.destination);
      source.onended = () => {
        if (playback === current) stopSummary();
      };
      source.start();
      voiceStatus.textContent = 'Cozmo is reading the summary.';
    } catch {
      if (playback === current) stopSummary('Voice summary unavailable. Select Hear summary to try again.');
    }
  }

  function metric(label, value) {
    const block = document.createElement('div');
    const name = document.createElement('dt');
    const amount = document.createElement('dd');
    name.textContent = label;
    amount.textContent = value;
    block.append(name, amount);
    totals.append(block);
  }

  function hasPrice(offer) {
    return offer?.url?.startsWith('https://') && Number.isFinite(offer.amount ?? offer.low);
  }

  function priceLink(label, url, listing) {
    const link = document.createElement('a');
    link.href = url;
    link.textContent = label;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    if (listing) link.title = listing;
    return link;
  }

  function priceAmount(offer, money) {
    const low = offer.amount ?? offer.low;
    return Number.isFinite(offer.high) && offer.high !== low
      ? `${money(low)} – ${money(offer.high)}`
      : money(low);
  }

  function quotePrice(label, offer, money, unavailable) {
    const block = document.createElement('div');
    const name = document.createElement('dt');
    const value = document.createElement('dd');
    name.textContent = label;
    block.append(name, value);
    if (!hasPrice(offer)) {
      value.className = 'quotation-unpriced';
      value.textContent = unavailable;
      return block;
    }

    const amount = document.createElement('strong');
    amount.textContent = priceAmount(offer, money);
    value.append(amount);

    const sources = document.createElement('div');
    sources.className = 'quotation-sources';
    const secondSource = offer.high_url?.startsWith('https://') && offer.high_url !== offer.url;
    const source = offer.source || 'Retailer listing';
    sources.append(priceLink(secondSource ? `Low · ${source}` : source, offer.url, offer.listing));
    if (secondSource) {
      const highSource = offer.high_source || 'Retailer listing';
      sources.append(priceLink(`High · ${highSource}`, offer.high_url, offer.high_listing));
    }
    value.append(sources);

    const market = [offer.country, offer.retrieved_at?.slice(0, 10), offer.condition_assumed].filter(Boolean);
    if (market.length) {
      const caption = document.createElement('small');
      caption.textContent = market.join(' · ');
      value.append(caption);
    }
    if (offer.converted && offer.original_currency && Number.isFinite(offer.original_amount)) {
      const conversion = document.createElement('small');
      conversion.textContent = `Converted from ${offer.original_currency} ${offer.original_amount.toLocaleString()}`;
      if (Number.isFinite(offer.high_original_amount) && offer.high_original_amount !== offer.original_amount) {
        conversion.append(` – ${offer.high_original_amount.toLocaleString()}`);
      }
      if (offer.rate_url?.startsWith('https://')) {
        conversion.append(' · ', priceLink('Exchange rate', offer.rate_url, offer.rate_date));
      }
      value.append(conversion);
    }
    return block;
  }

  function renderQuoteGroup(list, records, money, book) {
    list.parentElement.hidden = !records.length;
    list.replaceChildren();
    for (const record of records) {
      const line = document.createElement('li');
      const item = document.createElement('div');
      const name = document.createElement('h5');
      const meta = document.createElement('small');
      const values = document.createElement('dl');
      name.textContent = book ? record.title || 'Unidentified book' : record.description;
      meta.textContent = [book ? 'Book' : record.category, book ? record.author : record.brand_model,
                          record.provisional ? 'Provisional' : ''].filter(Boolean).join(' · ');
      values.className = 'quotation-values';
      const unavailable = book && record.status === 'needs_appraisal' ? 'Appraisal needed' : record.price_note || 'No sourced price';
      values.append(quotePrice('Replacement', record.replacement_cost, money, unavailable));
      if (book) values.append(quotePrice('Used value', record.used_value, money, unavailable));
      item.append(name, meta);
      line.append(item, values);
      list.append(line);
    }
  }

  function renderQuotation(books, items, unidentifiedCount, sums, money, priced) {
    quotationUnidentified.hidden = unidentifiedCount === 0;
    reviewUnidentified.textContent = `Review ${unidentifiedCount} unidentified ${unidentifiedCount === 1 ? 'entry' : 'entries'}`;
    const subtotal = sums.books_replacement_cost + sums.items_replacement_cost_low;
    const high = sums.books_replacement_cost + sums.items_replacement_cost_high;
    quotationSubtotal.textContent = priced ? priceAmount({low: subtotal, high}, money) : '—';
    const count = books.length + items.length;
    quotationCoverage.textContent = count
      ? `${priced} of ${count} items have a replacement estimate`
      : 'No identified items to price.';
    const priceOrder = record => hasPrice(record.replacement_cost) ? 0 : hasPrice(record.used_value) ? 1 : 2;
    const byPrice = (left, right) => priceOrder(left) - priceOrder(right);
    renderQuoteGroup(quotationRoomItems, items.sort(byPrice), money, false);
    renderQuoteGroup(quotationBooks, books.sort(byPrice), money, true);
  }

  function showReview(entry, record) {
    const row = document.createElement('li');
    const description = document.createElement('div');
    const title = document.createElement('span');
    title.className = 'row-name';
    title.textContent = record ? record.title || record.description || 'Unreadable book' : entry.ref_id;
    const text = document.createElement('span');
    text.className = 'row-meta';
    text.textContent = entry.reason;
    description.append(title, text);
    const actions = document.createElement('div');
    actions.className = 'row-actions';
    if (entry.frame_ref) {
      const link = document.createElement('a');
      link.href = `/evidence/${claimView.id}/${entry.frame_ref}`;
      link.textContent = 'Frame';
      link.target = '_blank';
      link.rel = 'noopener';
      actions.append(link);
    }
    if (record) {
      const button = document.createElement('button');
      button.textContent = 'Review';
      button.addEventListener('click', () => inventory.review(record.id));
      actions.append(button);
    }
    row.append(description, actions);
    queue.append(row);
  }

  function render(packet) {
    const view = claimView;
    view.packet = packet;
    const { books, items, room, comparison, metrics, totals: sums, review_queue: flags } = packet;
    const records = new Map([...books, ...items].map(record => [record.id, record]));
    const identifiedBooks = books.filter(record => !inventory.isUnidentified(record));
    const identifiedItems = items.filter(record => !inventory.isUnidentified(record));
    const priced = [...identifiedBooks, ...identifiedItems].filter(record => hasPrice(record.replacement_cost)).length;
    const hasEstimates = Number.isFinite(metrics.pricing_s);
    const showEstimates = view.showPrices && !view.localSearch && hasEstimates;
    const secondMarket = packet.sweep.country === 'GB' ? 'India' : 'UK';
    const currency = packet.sweep.currency;
    const money = new Intl.NumberFormat(undefined, { style: 'currency', currency, currencyDisplay: 'code' }).format;
    const area = value => value == null ? '—' : `${value} m²`;
    totals.replaceChildren();
    metric('Books', `${books.length} · ${sums.books_identified} titled`);
    metric('Other items', items.length);
    if (showEstimates) {
      metric('Book replacement', books.some(book => hasPrice(book.replacement_cost)) ? money(sums.books_replacement_cost) : '—');
      metric('Used books', books.some(book => hasPrice(book.used_value)) ? money(sums.books_used_value) : '—');
      const low = sums.items_replacement_cost_low;
      const high = sums.items_replacement_cost_high;
      metric('Other items replacement', low ? priceAmount({low, high}, money) : '—');
    }
    metric('Floor', area(room.floor_area_m2));
    metric('Walls', area(room.wall_area_m2));
    status.textContent = `I logged ${books.length} books and ${items.length} other items. ` +
      (showEstimates ? `${priced} have replacement prices. ` : '') + `${flags.length} entries need review.`;
    read.hidden = !window.AudioContext;
    details.hidden = false;
    const checkingPrices = Boolean(view.showPrices && view.localSearch);
    prices.disabled = !(packet.books.length || items.length) || checkingPrices || Boolean(view.compareSearch);
    prices.setAttribute('aria-busy', String(checkingPrices));
    priceLabel.textContent = checkingPrices ? 'Checking prices…' : showEstimates ? 'Refresh prices' : 'Check prices';
    comparisonDetails.hidden = !showEstimates || !identifiedBooks.length;
    compare.disabled = Boolean(view.compareSearch);
    compare.textContent = `Compare book prices in ${secondMarket}`;
    quotationTotal.hidden = quotationResults.hidden = !showEstimates;
    if (!showEstimates) quotationCoverage.textContent = 'Replacement estimates for books and other items.';
    priceActivity.hidden = !view.showPrices || !(checkingPrices || view.priceError);
    priceSpinner.hidden = !checkingPrices;
    priceMessage.textContent = checkingPrices ? 'Checking retailer prices…' : view.priceError;
    if (showEstimates) {
      const notes = [`${packet.sweep.country} · ${currency}. Estimates use retailer asking prices. Items without a replacement price are excluded from the subtotal.`];
      if (metrics.pricing_timed_out) notes.push('Search timed out. Partial results saved.');
      if (metrics.pricing_pending) notes.push('Some items changed. Refresh prices to check them.');
      coverage.textContent = notes.join(' ');
      comparisonNote.textContent = view.compareSearch ? `Checking book prices in ${secondMarket}…`
        : view.comparisonError || `Compare up to 10 books in a second market. The claim subtotal uses ${currency}.`;
      if (comparison && !view.compareSearch && !view.comparisonError) {
        const quotes = Object.values(comparison.quotes);
        const matches = quotes.filter(quote => hasPrice(quote.replacement_cost) || hasPrice(quote.used_value)).length;
        const unavailable = comparison.unavailable_stores?.length ? ' A retailer lookup was unavailable.' : '';
        comparisonNote.append(` ${matches} of ${quotes.length} books have a sourced ${comparison.currency} price.${unavailable} `,
          priceLink('View comparison', `/evidence/${view.id}/report.html#market-comparison`));
      }
      renderQuotation(identifiedBooks, identifiedItems, records.size - identifiedBooks.length - identifiedItems.length,
        sums, money, priced);
    }
    document.querySelector('#queue-heading').textContent = `Review queue · ${flags.length}`;
    queue.replaceChildren();
    for (const entry of flags) showReview(entry, records.get(entry.ref_id));
  }

  async function refresh() {
    const view = claimView;
    if (!view?.id) return;
    const request = ++version;
    try {
      const response = await fetch(`/evidence/${view.id}/claim_packet.json`, { cache: 'no-store' });
      if (!response.ok) throw new Error('Could not load the claim. Reopen the saved sweep to retry.');
      const packet = await response.json();
      if (request !== version) return;
      render(packet);
      if (view.autoPrice) {
        view.autoPrice = false;
        if (packet.metrics.pricing_pending) void search();
      }
      if (captureAudio && view === claimView) {
        const audio = captureAudio;
        captureAudio = null;
        if (!playback && audio.state === 'running') speak(audio);
        else audio.close().catch(() => {});
      }
    } catch (error) {
      if (request === version) status.textContent = error.message;
    }
  }

  async function search(secondMarket = false) {
    const view = claimView;
    const key = secondMarket ? 'compareSearch' : 'localSearch';
    if (!view?.packet || view[key]) return;
    const errorKey = secondMarket ? 'comparisonError' : 'priceError';
    view[errorKey] = '';
    view[key] = true;
    render(view.packet);
    try {
      const response = await fetch(`/api/sweeps/${view.id}/prices?compare=${secondMarket}`, { method: 'POST' });
      if (!response.ok) throw new Error('Price lookup failed. Check your connection and retry.');
      if (view === claimView) await refresh();
    } catch (error) {
      view[errorKey] = error.message;
    } finally {
      view[key] = false;
      if (view === claimView) render(view.packet);
    }
  }

  async function open(id, frames, audio = null) {
    version++;
    const view = { id, showPrices: false, priceError: '', autoPrice: Boolean(audio && autoPrice.checked) };
    claimView = view;
    stopSummary();
    captureAudio?.close().catch(() => {});
    captureAudio = audio;
    read.hidden = details.hidden = true;
    reviewDetails.open = false;
    comparisonDetails.open = false;
    measurements.open(id, frames);
    status.textContent = id ? 'Preparing the claim…' : 'Finish documenting to prepare the claim.';
    if (!id) return;
    const base = `/evidence/${id}/`;
    document.querySelector('#claim-json').href = base + 'claim_packet.json';
    document.querySelector('#claim-report').href = base + 'report.html';
    document.querySelector('#claim-zip').href = base + 'packet.zip';
    await refresh();
  }

  read.addEventListener('click', () => {
    if (playback) stopSummary();
    else if (claimView?.packet) {
      const audio = captureAudio ?? new AudioContext();
      captureAudio = null;
      speak(audio);
    }
  });
  prices.addEventListener('click', () => {
    const view = claimView;
    const refreshRequested = view.showPrices && Number.isFinite(view.packet.metrics.pricing_s);
    view.showPrices = true;
    if (!view.localSearch && (refreshRequested || view.packet.metrics.pricing_pending)) void search();
    else render(view.packet);
  });
  compare.addEventListener('click', () => search(true));
  reviewUnidentified.addEventListener('click', () => {
    document.querySelector('#inventory-tab').click();
    inventory.showUnidentified();
  });
  document.addEventListener('measurements-saved', refresh);
  document.addEventListener('inventory-changed', refresh);
  return { open };
})();
