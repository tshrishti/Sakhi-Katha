let buyerData = null;
let buyerProducts = [];
let buyerLive = null;
let buyerTabsReady = false;
let buyerCart = {};

const buyerMoney = value => `₹${Number(value || 0).toLocaleString('en-IN')}`;
const buyerDate = value => value ? new Date(value * 1000).toLocaleDateString('en-IN', {day:'numeric', month:'short', year:'numeric'}) : 'Not set';
const buyerSafe = value => esc(value || '');

function buyerShell() {
  if (document.getElementById('buyer-dashboard')) return;
  document.getElementById('m').innerHTML = `<section id="buyer-dashboard">
    <div class="dashboard-heading"><div><p class="muted">Your orders, from request to delivery</p><h1>Buyer dashboard</h1></div><span id="buyer-live" class="live-status">Connecting</span></div>
    <div id="buyer-offline" class="offline-banner" hidden>Live updates are reconnecting.</div>
    <nav class="dashboard-tabs" role="tablist" aria-label="Buyer dashboard">
      <button role="tab" data-tab="home" aria-controls="buyer-panel">Home</button>
      <button role="tab" data-tab="orders" aria-controls="buyer-panel">Orders <span id="buyer-orders-badge" class="tab-badge" hidden></span></button>
      <button role="tab" data-tab="catalogue" aria-controls="buyer-panel">Catalogue</button>
      <button role="tab" data-tab="new" aria-controls="buyer-panel">New order</button>
      <button role="tab" data-tab="group" aria-controls="buyer-panel">Group</button>
      <button role="tab" data-tab="me" aria-controls="buyer-panel">Me</button>
    </nav>
    <section id="buyer-panel" role="tabpanel" tabindex="0"></section>
  </section>`;
  if (!buyerTabsReady) {
    SakhiTabs.install(document.getElementById('buyer-dashboard'), renderBuyerTab, 'home');
    buyerTabsReady = true;
  }
}

function buyerPending(order) {
  if (order.status === 'quoted') return 'Quote ready for your approval';
  if (order.status === 'dispatched') return 'Confirm what arrived';
  if (order.status === 'blocked') return 'Your group has reported a delivery hold';
  return '';
}

function buyerOrderCard(order) {
  const shipments = order.delivery?.shipments || [];
  const lastShipment = shipments[shipments.length - 1];
  const cancellable = ['submitted','quoted','accepted','planned'].includes(order.status);
  const milestones = order.payment_milestones || {};
  const counter = order.counter_offer;
  const paymentMarkup = `<section class="payment-plan"><h4>Fair payment plan</h4>
    ${['advance','production','delivery'].map(key=>{
      const milestone=milestones[key];
      if(!milestone)return '';
      return `<p><b>${buyerSafe(milestone.label)}</b> · ${buyerMoney(milestone.amount)} · ${milestone.status==='paid'?'<span class="ok">Received</span>':'<span class="muted">Pending</span>'}${milestone.status==='paid'?` · Demo receipt ${esc(milestone.demo_reference||'')}`:''}</p>`;
    }).join('')}
    ${['advance','production','delivery'].map(key=>{
      const milestone=milestones[key];
      if(!milestone||milestone.status==='paid')return '';
      if(key==='production' && Number(order.progress_pct||0)<50)return '';
      if(key==='delivery' && !['closed','partially_delivered'].includes(order.status))return '';
      return `<button class="secondary" onclick="buyerDemoPayment(${order.id},'${key}')">Pay ${esc(milestone.percent)}% demo</button>`;
    }).join('')}
  </section>`;
  return `<article class="card buyer-order" data-order-id="${order.id}">
    <div class="dashboard-heading"><div><h3>Order #${order.id} · ${buyerSafe(order.order.product || 'Order')}</h3>
      <p>${Number(order.order.qty)} pieces · ${buyerSafe(order.group)}</p></div>${chip(order.status, order.status_label)}</div>
    <p>Delivery target: ${buyerDate(order.due_at)}${order.days_left == null ? '' : ` · ${order.days_left} day(s) left`}</p>
    <div class="buyer-progress" role="img" aria-label="${Number(order.progress_pct || 0)} percent of reported work complete"><span style="width:${Math.max(0,Math.min(100,Number(order.progress_pct||0)))}%"></span></div>
    <p>${Number(order.progress_pct || 0)}% work reported complete · progress is based on member reports</p>
    ${order.quote ? `<p>Your quote: ${buyerMoney(order.quote)} per piece</p>` : ''}
    ${counter ? `<p class="${counter.status==='pending'?'warn':''}">Your counter-offer: ${buyerMoney(counter.amount)} per piece · ${esc(counter.status)}${counter.note ? ` · ${esc(counter.note)}` : ''}</p>` : ''}
    ${['submitted','quoted'].includes(order.status) ? `<div class="row"><label for="counter-${order.id}">Offer a counterprice (₹/piece)</label><input id="counter-${order.id}" type="number" min="0.01" step="0.01" value="${esc(counter?.status==='pending'?counter.amount:(order.quote||order.order.offered_price||''))}"><input id="counter-note-${order.id}" maxlength="300" placeholder="Optional note"><button class="secondary" onclick="buyerCounterOffer(${order.id})">${counter?.status==='pending'?'Update offer':'Send counter-offer'}</button></div>` : ''}
    ${order.buyer_payment?.status && order.buyer_payment.status !== 'not_recorded' ? `<p>Payment record: ${buyerSafe(order.buyer_payment.status)} · ${buyerMoney(order.buyer_payment.amount)}${order.buyer_payment.note ? ` · ${buyerSafe(order.buyer_payment.note)}` : ''}</p>` : ''}
    ${order.status === 'quoted' ? `<button onclick="buyerAccept(${order.id})">✓ Accept quote</button>` : ''}
    ${paymentMarkup}
    ${lastShipment && order.status === 'dispatched' ? `<button onclick="buyerSignoff(${order.id},${Number(lastShipment.qty)})">Confirm delivery</button>` : ''}
    ${cancellable ? `<button class="red" onclick="buyerCancel(${order.id})">Cancel before work starts</button>` : ''}
    ${order.status === 'blocked' ? `<p class="warn">On hold${order.delivery?.blocked?.reason ? `: ${buyerSafe(order.delivery.blocked.reason)}` : ''}</p>` : ''}
    ${shipments.map(shipment => `<p class="muted">Shipment ${Number(shipment.i)+1}: ${shipment.qty} pieces${shipment.courier ? ` via ${buyerSafe(shipment.courier)}` : ''}${shipment.tracking ? ` · ${buyerSafe(shipment.tracking)}` : ''}${shipment.received != null ? ` · You received ${Number(shipment.received)}` : ''}${shipment.has_photo ? ` · <a href="/api/buyer/orders/${order.id}/delivery/${Number(shipment.i)}/photo" target="_blank" rel="noopener">View delivery photo</a>` : ''}</p>`).join('')}
    ${order.status === 'closed' && !order.rating ? `<div class="row"><label for="rating-${order.id}">Rate your group</label><select id="rating-${order.id}"><option value="">Choose 1–5</option><option value="5">5 · Excellent</option><option value="4">4 · Good</option><option value="3">3 · Okay</option><option value="2">2 · Poor</option><option value="1">1 · Very poor</option></select><input id="rating-note-${order.id}" maxlength="300" placeholder="Optional comment"><button class="secondary" onclick="buyerRate(${order.id})">Submit rating</button></div>` : ''}
    ${order.rating ? `<p>Thank you for rating this group ${order.rating.stars}/5${order.rating.comment ? ` · ${buyerSafe(order.rating.comment)}` : ''}</p>` : ''}
  </article>`;
}

function renderBuyerTab(view = SakhiTabs.current('home')) {
  if (!buyerData) return;
  const tabs = [...document.querySelectorAll('#buyer-dashboard [role="tab"]')];
  const selected = ['home','orders','catalogue','new','group','me'].includes(view.tab) ? view.tab : 'home';
  tabs.forEach(tab => {
    const active = tab.dataset.tab === selected;
    tab.setAttribute('aria-selected', String(active));
    tab.tabIndex = active ? 0 : -1;
  });
  const needs = buyerData.orders.filter(order => buyerPending(order)).length;
  const badge = document.getElementById('buyer-orders-badge');
  badge.textContent = needs || '';
  badge.hidden = !needs;
  const panel = document.getElementById('buyer-panel');
  panel.className = `buyer-panel buyer-${selected}-panel`;
  if (selected === 'home') renderBuyerHome();
  else if (selected === 'orders') renderBuyerOrders();
  else if (selected === 'catalogue') renderBuyerCatalogue();
  else if (selected === 'new') renderBuyerNewOrder();
  else if (selected === 'group') renderBuyerGroups();
  else renderBuyerMe();
}

function renderBuyerHome() {
  const active = buyerData.orders.filter(order => !['closed','cancelled'].includes(order.status));
  const needs = buyerData.orders.filter(order => buyerPending(order));
  const activity = buyerData.activity || [];
  document.getElementById('buyer-panel').innerHTML = `<section class="buyer-kpis">
    <article class="kpi"><strong>${active.length}</strong><span>Active orders</span></article>
    <article class="kpi"><strong>${needs.length}</strong><span>Needs your attention</span></article>
    <article class="kpi"><strong>${buyerData.orders.filter(order => order.status === 'closed').length}</strong><span>Delivered and closed</span></article>
  </section><section class="card needs-card"><h2>Needs you</h2>${needs.length ? needs.map(order => `<p class="decision-row"><span>${buyerPending(order)} · Order #${order.id}</span><button class="secondary" onclick="location.hash='#orders'">Open</button></p>`).join('') : '<p class="muted">Nothing needs your attention right now.</p>'}</section>
  <section class="card active-card"><h2>Active orders</h2>${active.length ? active.slice(0,4).map(buyerOrderCard).join('') : '<p class="muted">No active orders. Start a new order when you are ready.</p>'}<button class="secondary" onclick="location.hash='#orders'">View all orders</button></section>
  <section class="card recent-card"><h2>Recent updates</h2>${activity.length ? activity.map(item => `<p class="member-update">${buyerSafe(item.summary)}${item.order_id ? ` · Order #${item.order_id}` : ''} <span class="muted">${buyerDate(item.ts)}</span></p>`).join('') : '<p class="muted">Your order updates will appear here.</p>'}</section>`;
}

function renderBuyerOrders() {
  const orders = buyerData.orders;
  document.getElementById('buyer-panel').innerHTML = `<section class="card"><div class="dashboard-heading"><div><h2>My orders</h2><p class="muted">Only your order and delivery information is shown here.</p></div>
    <select id="buyer-status-filter" aria-label="Filter orders" onchange="buyerFilterOrders(this.value)"><option value="">All statuses</option>${[...new Map(orders.map(order=>[order.status,order.status_label||order.status.replaceAll('_',' ')]))].map(([status,label])=>`<option value="${esc(status)}">${esc(label)}</option>`).join('')}</select>
  </div><div id="buyer-order-list" class="buyer-order-list">${orders.length ? orders.map(buyerOrderCard).join('') : '<p class="muted">No orders yet.</p>'}</div></section>`;
}

function buyerFilterOrders(status) {
  document.querySelectorAll('#buyer-order-list [data-order-id]').forEach(card => {
    const order = buyerData.orders.find(item => String(item.id) === card.dataset.orderId);
    card.hidden = Boolean(status && order?.status !== status);
  });
}

function renderBuyerCatalogue() {
  const products = buyerProducts.filter(product => product.active !== false);
  const cartItems = Object.values(buyerCart);
  const total = cartItems.reduce((sum, item) => sum + Number(item.price || 0) * Number(item.qty || 0), 0);
  document.getElementById('buyer-panel').innerHTML = `<section class="buyer-catalogue">
    <div class="catalogue-heading"><div><h2>SHG catalogue</h2><p class="muted">Browse products made by the group, then place the full cart.</p></div>
      <div class="cart-summary"><b>Cart · ${cartItems.reduce((sum,item)=>sum+Number(item.qty||0),0)} pieces</b><strong>${buyerMoney(total)}</strong>
      ${cartItems.length ? '<button onclick="buyerCheckoutCart()">Place cart order</button>' : '<button class="secondary" disabled>No items</button>'}</div></div>
    <div class="catalogue-grid">${products.map(product => {
      const cart = buyerCart[product.key];
      return `<article class="card catalogue-card">
        ${product.image ? `<img src="${esc(product.image)}" alt="${esc(product.label)}" loading="lazy">` : '<div class="catalogue-placeholder">Product photo</div>'}
        <h3>${esc(product.label)}</h3><p class="muted">${esc(product.description || 'Made by the SHG')}</p>
        <div class="catalogue-price"><strong>${buyerMoney(product.price)}</strong><span>per ${esc(product.unit || 'piece')}</span></div>
        <label class="field">Quantity<input id="catalogue-qty-${esc(product.key)}" type="number" min="1" max="100000" value="${cart?.qty || 1}"></label>
        ${cart ? `<button class="secondary" onclick="buyerRemoveFromCart('${esc(product.key)}')">Remove</button>` : `<button onclick="buyerAddToCart('${esc(product.key)}')">Add to cart</button>`}
      </article>`;
    }).join('')}</div>
  </section>`;
}

function buyerAddToCart(key) {
  const product = buyerProducts.find(item => item.key === key);
  const qtyInput = document.getElementById(`catalogue-qty-${key}`);
  const qty = Number(qtyInput?.value || 1);
  if (!product || qty < 1) { toast('Enter a valid quantity.', 1); return; }
  buyerCart[key] = {...product, qty};
  toast(`${product.label} added to cart`);
  renderBuyerCatalogue();
}

function buyerRemoveFromCart(key) {
  delete buyerCart[key];
  renderBuyerCatalogue();
}

async function buyerCheckoutCart() {
  const items = Object.values(buyerCart);
  if (!items.length) return;
  const groupId = Number(document.getElementById('buyer-order-group')?.value || buyerData.preferred_group_id);
  const groups = buyerData.groups || [];
  const group = groups.find(item => Number(item.id) === groupId) || groups[0];
  if (!group) { toast('Choose a group first.', 1); location.hash = '#group'; return; }

  const deliveryDays = prompt('Delivery needed in how many days?', '7');
  if (deliveryDays === null) return;
  if (!/^\d+$/.test(deliveryDays) || Number(deliveryDays) < 1) { toast('Enter a valid delivery duration.', 1); return; }
  const address = prompt('Delivery address:', '') || '';
  const colour = prompt('Colour or special preference (optional):', '') || '';

  try {
    const created = [];
    for (const item of items) {
      const order = await api('/buyer/orders/form', 'POST', {
        group_id:Number(group.id),
        product:item.key,
        qty:item.qty,
        offered_price:item.price,
        deadline_days:Number(deliveryDays),
        colour,
        delivery_address:address,
        specifications:`Catalogue cart item: ${item.label}`,
        reference_photo:''
      });
      created.push(order);
    }
    const text = `Hello, I want to place this cart order through Sakhi Khata:\n${items.map(item=>`• ${item.label} × ${item.qty} = ₹${Number(item.price)*Number(item.qty)}`).join('\n')}\nAddress: ${address || 'To be confirmed'}\nOrder(s): ${created.map(order=>`#${order.id}`).join(', ')}`;
    buyerCart = {};
    toast(`${created.length} cart order(s) sent`);
    await loadBuyer();
    const phone = String(group.leader_phone || '').replace(/\D/g,'');
    if (phone) window.open(`https://wa.me/${phone.startsWith('91') ? phone : '91'+phone}?text=${encodeURIComponent(text)}`, '_blank', 'noopener');
    else window.open(`https://wa.me/?text=${encodeURIComponent(text)}`, '_blank', 'noopener');
  } catch (error) {
    toast(error.message, 1);
  }
}

function renderBuyerNewOrder() {
  const groups = buyerData.groups || [];
  const groupOptions = groups.map(group => `<option value="${group.id}" ${Number(group.id) === Number(buyerData.preferred_group_id) ? 'selected' : ''}>${buyerSafe(group.name)} · ${buyerSafe(group.village)}</option>`).join('');
  const productOptions = buyerProducts.map(product => `<option value="${esc(product.key)}">${buyerSafe(product.label)} · ${buyerMoney(product.price)}</option>`).join('') + '<option value="custom">Custom product (not in catalogue)</option>';
  document.getElementById('buyer-panel').innerHTML = `<section class="card buyer-form">
    <div class="dashboard-heading"><div><h2>Place a new order</h2><p class="muted">The group sees the contact number on your account so it can confirm details.</p></div>
      <button class="secondary" onclick="buyerRepeatLast()">Repeat last order</button></div>
    <label class="field">Choose a group<select id="buyer-order-group" required>${groupOptions}</select></label>
    <div class="buyer-form-grid"><label class="field">Product<select id="buyer-product" onchange="buyerToggleCustomProduct()">${productOptions}</select></label>
      <label class="field" id="buyer-custom-product-field" hidden>Custom product name<input id="buyer-custom-product" maxlength="100" placeholder="e.g. School uniform apron"></label>
      <label class="field">Quantity<input id="buyer-qty" type="number" min="1" max="100000" required></label>
      <label class="field">Your offer per piece (₹)<input id="buyer-offer" type="number" min="0.01" step="0.01" required></label>
      <label class="field">Delivery in days<input id="buyer-days" type="number" min="1" max="365" required></label>
      <label class="field">Colour<input id="buyer-colour" maxlength="80"></label>
      <label class="field">Delivery address<input id="buyer-address" maxlength="300"></label>
    </div>
    <label class="field">Specifications<textarea id="buyer-specs" maxlength="1000" placeholder="Size, packaging, or other requirements"></textarea></label>
    <label class="field">Reference photo (optional)<input id="buyer-reference-photo" type="file" accept="image/jpeg,image/png,image/webp"><span class="muted">A clear photo of the item you want made. The group leader can view it with the sample.</span></label>
    <button onclick="buyerPlaceOrder()">Send order</button>
  </section>`;
}

function buyerToggleCustomProduct() {
  const custom = document.getElementById('buyer-product')?.value === 'custom';
  const field = document.getElementById('buyer-custom-product-field');
  if (field) field.hidden = !custom;
  if (custom) document.getElementById('buyer-custom-product')?.focus();
}

function renderBuyerGroups() {
  const groups = buyerData.groups || [];
  document.getElementById('buyer-panel').innerHTML = `<section class="card"><h2>Choose your group</h2><p class="muted">Supplier information uses recorded orders only. It is not a credit score. Groups with fewer than three deliveries are not rated.</p>
    <div class="buyer-group-list">${groups.map(group => `<article class="card buyer-group">
      <h3>${buyerSafe(group.name)}</h3><p>${buyerSafe(group.village)}</p>
      <p>${group.orders_delivered < 3 ? 'Too few orders to rate' : `${group.orders_delivered} recorded deliveries`}</p>
      ${group.orders_delivered >= 3 ? `<p>On-time delivery: ${group.on_time_pct == null ? 'Not enough due-date data' : `${group.on_time_pct}%`}</p><p>First-pass quality: ${group.first_pass_quality_pct == null ? 'Not recorded' : `${group.first_pass_quality_pct}%`}</p><p>Average buyer rating: ${group.average_rating == null ? 'No ratings yet' : `${group.average_rating}/5`}</p>` : ''}
      ${Number(group.id) === Number(buyerData.preferred_group_id) ? '<span class="chip approved">Selected</span>' : `<button class="secondary" onclick="buyerChooseGroup(${Number(group.id)})">Choose this group</button>`}
      <button class="secondary" onclick="buyerViewPassport(${Number(group.id)},this)">View digital passport</button>
      <div class="buyer-passport" id="buyer-passport-${Number(group.id)}" hidden></div>
      ${group.passport_note ? `<p class="muted">${buyerSafe(group.passport_note)}</p>` : ''}
    </article>`).join('') || '<p class="muted">No groups are available.</p>'}</div>
  </section>`;
}

function renderBuyerMe() {
  const profile = buyerData.profile || {};
  document.getElementById('buyer-panel').innerHTML = `<section class="card"><h2>My account</h2>
    <p>Name: <b>${buyerSafe(profile.name)}</b></p><p>Language: ${buyerSafe(profile.language || 'English')}</p>
    <p>Consent record: ${profile.consented ? 'Recorded' : 'Not recorded'}</p>
    <p class="muted">The group fulfilling an order can see your contact number to confirm the order and delivery. Other groups cannot see your order details.</p>
    ${!profile.consented ? `<button onclick="api('/me/consent','POST').then(loadBuyer).catch(e=>toast(e.message,1))">Record consent</button>` : ''}
    <p class="muted">Change language from the menu in the top bar. English, हिन्दी and Hinglish are currently available.</p>
  </section>`;
}

async function buyerAccept(id) {
  try { await api(`/buyer/orders/${id}/accept`, 'POST'); toast('Quote accepted'); await loadBuyer(); }
  catch (error) { toast(error.message, 1); }
}

async function buyerCounterOffer(id) {
  const amount = document.getElementById(`counter-${id}`).value;
  const note = document.getElementById(`counter-note-${id}`).value;
  if (!amount || Number(amount) <= 0) { toast('Enter a valid counterprice.', 1); return; }
  try {
    await api(`/buyer/orders/${id}/counter`, 'POST', {amount:Number(amount), note});
    toast('Counter-offer sent to the group');
    await loadBuyer();
  } catch (error) {
    toast(error.message, 1);
  }
}

async function buyerDemoPayment(id, milestone) {
  try {
    await api(`/buyer/orders/${id}/payment/demo`, 'POST', {milestone});
    toast(`Demo ${milestone} payment received`);
    await loadBuyer();
  } catch (error) {
    toast(error.message, 1);
  }
}

async function buyerCancel(id) {
  const reason = prompt('Optional reason for cancelling this order:');
  if (reason === null) return;
  try { await api(`/buyer/orders/${id}/cancel`, 'POST', {reason}); toast('Order cancelled'); await loadBuyer(); }
  catch (error) { toast(error.message, 1); }
}

async function buyerSignoff(id, sent) {
  const received = prompt(`How many pieces arrived? The group sent ${sent}.`, String(sent));
  if (received === null) return;
  if (!/^\d+$/.test(received) || Number(received) > sent) { toast(`Enter a whole number from 0 to ${sent}.`, 1); return; }
  const short = Number(received) < sent;
  const final = short && confirm('Accept the shortfall and close this order? Choose Cancel to ask the group to send the remaining pieces.');
  try {
    const result = await api(`/buyer/orders/${id}/signoff`, 'POST', {received:Number(received), final, note:''});
    toast(result.status === 'closed' ? 'Delivery confirmed. Please rate your group.' : 'Delivery recorded; the remaining pieces are still expected.');
    await loadBuyer();
  } catch (error) { toast(error.message, 1); }
}

async function buyerRate(id) {
  const stars = document.getElementById(`rating-${id}`).value;
  if (!stars) { toast('Choose a rating from 1 to 5.', 1); return; }
  const comment = document.getElementById(`rating-note-${id}`).value;
  try { await api(`/buyer/orders/${id}/rating`, 'POST', {stars:Number(stars), comment}); toast('Thank you for your feedback'); await loadBuyer(); }
  catch (error) { toast(error.message, 1); }
}

async function buyerChooseGroup(id) {
  try { await api('/buyer/group', 'POST', {group_id:id}); await loadBuyer(); toast('Group preference saved'); }
  catch (error) { toast(error.message, 1); }
}

async function buyerViewPassport(id, button) {
  const target = document.getElementById(`buyer-passport-${id}`);
  if (!target) return;
  if (!target.hidden) { target.hidden = true; button.textContent = 'View digital passport'; return; }
  try {
    const passport = await api(`/buyer/groups/${id}/passport`);
    target.hidden = false;
    target.innerHTML = `<p><b>${esc(passport.badge_label)} · ${passport.score}/100</b></p>
      <p>${passport.member_count} active members · ${passport.declared_daily_capacity} pieces/day capacity</p>
      <p>On-time: ${passport.on_time_pct == null ? 'Not enough data' : passport.on_time_pct+'%'}</p>
      <p>Quality: ${passport.quality_pct == null ? 'Not enough data' : passport.quality_pct+'%'}</p>
      <p>Buyer rating: ${passport.average_rating == null ? 'No ratings' : passport.average_rating+'/5'}</p>
      <p class="muted">Skills: ${esc((passport.skills || []).join(', ') || 'Not recorded')}</p>`;
    button.textContent = 'Hide digital passport';
  } catch (error) {
    toast(error.message, 1);
  }
}

async function buyerPlaceOrder() {
  const photoFile = document.getElementById('buyer-reference-photo').files[0];
  let reference_photo = '';
  if (photoFile) {
    try { reference_photo = await buyerPrepareReferencePhoto(photoFile); }
    catch (error) { toast(error.message, 1); return; }
  }
  const details = {
    group_id:Number(document.getElementById('buyer-order-group').value),
    product:document.getElementById('buyer-product').value,
    custom_product:document.getElementById('buyer-custom-product')?.value || '',
    qty:document.getElementById('buyer-qty').value,
    offered_price:document.getElementById('buyer-offer').value,
    deadline_days:document.getElementById('buyer-days').value,
    colour:document.getElementById('buyer-colour').value,
    delivery_address:document.getElementById('buyer-address').value,
    specifications:document.getElementById('buyer-specs').value,
    reference_photo
  };
  try { const order = await api('/buyer/orders/form', 'POST', details); toast(`Order #${order.id} sent to ${order.group}`); location.hash = '#orders'; await loadBuyer(); }
  catch (error) { toast(error.message, 1); }
}

function buyerPrepareReferencePhoto(file) {
  if (!file.type.startsWith('image/')) return Promise.reject(new Error('Choose an image file.'));
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const image = new Image();
    image.onload = () => {
      URL.revokeObjectURL(url);
      const scale = Math.min(1, 1280 / Math.max(image.naturalWidth, image.naturalHeight));
      const canvas = document.createElement('canvas');
      canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
      canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
      canvas.getContext('2d').drawImage(image, 0, 0, canvas.width, canvas.height);
      const data = canvas.toDataURL('image/jpeg', 0.82);
      if (data.length > 2000000) reject(new Error('That photo is still too large. Choose a smaller image.'));
      else resolve(data);
    };
    image.onerror = () => { URL.revokeObjectURL(url); reject(new Error('That file is not a readable photo.')); };
    image.src = url;
  });
}

async function buyerRepeatLast() {
  try {
    const last = await api('/buyer/last-order');
    if (!last?.order) { toast('There is no previous order to repeat.'); return; }
    const order = last.order;
    if (buyerData.preferred_group_id == null) buyerData.preferred_group_id = last.group_id;
    document.getElementById('buyer-order-group').value = String(last.group_id);
    document.getElementById('buyer-product').value = order.product_key || order.product || buyerProducts[0]?.key || '';
    document.getElementById('buyer-qty').value = order.qty || '';
    document.getElementById('buyer-offer').value = order.offered_price || '';
    document.getElementById('buyer-days').value = order.deadline_days || '';
    document.getElementById('buyer-colour').value = order.colour || '';
    document.getElementById('buyer-address').value = order.delivery_address || '';
    document.getElementById('buyer-specs').value = order.specifications || '';
    toast('Previous order details copied. Check them before sending.');
  } catch (error) { toast(error.message, 1); }
}

async function loadBuyer() {
  try {
    const [data, products] = await Promise.all([api('/buyer/home'), buyerProducts.length ? Promise.resolve(buyerProducts) : api('/buyer/products')]);
    buyerData = data;
    buyerProducts = products;
    buyerShell();
    renderBuyerTab(SakhiTabs.current('home'));
    if (!buyerLive && window.SakhiLive) {
      buyerLive = SakhiLive.start({
        scope:['orders','activity'],
        onEvent: batch => {
          if (batch.some(item => item.type === 'resync' || item.type === 'poll' || item.refresh?.some(scope => ['orders','activity'].includes(scope)))) loadBuyer();
        },
        onState: info => {
          const label = document.getElementById('buyer-live');
          const banner = document.getElementById('buyer-offline');
          if (!label || !banner) return;
          label.textContent = `${info.state === 'live' ? 'Live' : info.state === 'polling' ? 'Reconnecting' : 'Offline'} · updated ${info.secondsAgo}s ago`;
          label.className = `live-status ${info.state === 'live' ? '' : 'reconnecting'}`;
          banner.hidden = info.state === 'live';
        }
      });
    }
  } catch (error) { toast(error.message, 1); }
}

boot('buyer', 'Buyer').then(loadBuyer);
