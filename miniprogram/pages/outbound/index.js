const { request, upload } = require('../../utils/request');
const { getApiBase, requireSession } = require('../../utils/session');
const { formatBeijing } = require('../../utils/time');
const {
  clearSubmissionKey,
  getOrCreateSubmissionKey,
  hasSubmissionKey,
  isAmbiguousSubmissionError,
} = require('../../utils/workflow');

const STATUS_LABELS = {
  PENDING: '待出库',
  IN_PROGRESS: '出库中',
  PARTIAL: '部分出库',
  OUTBOUND: '已出库',
  LOADED: '已装车',
  EXCEPTION: '异常',
};

function statusClass(status) {
  if (status === 'LOADED') return 'chip-success';
  if (['PARTIAL', 'IN_PROGRESS', 'EXCEPTION'].includes(status)) return 'chip-warning';
  return '';
}

function numberText(value) {
  const number = Number(value || 0);
  return Number.isInteger(number) ? String(number) : number.toFixed(3);
}

function loadingSubmissionScope(session, orderId) {
  return `loading-submit:${session.user.username}:${orderId}`;
}

// D-36: whoever hands the goods over may also record the receiver's signature;
// the backend allows the same roles as the rest of the mobile outbound flow.
const HANDOVER_ROLES = ['SHIPYARD_MANAGER', 'OUTBOUND'];

function canRecordHandover(session) {
  const role = session && session.user ? session.user.role : '';
  return HANDOVER_ROLES.includes(role);
}

// One decorator for both entry paths (`openOrder` and the loading confirmation
// response) so every timestamp on this page — loading time, task confirmation
// time and handover time — goes through the same Beijing formatter.
function decorateDetail(data) {
  const loading = data.order.loading
    ? {
      ...data.order.loading,
      loaded_at_text: formatBeijing(data.order.loading.loaded_at),
    }
    : data.order.loading;
  const tasks = (data.tasks || []).map((task) => ({
    ...task,
    status_label: STATUS_LABELS[task.status] || task.status,
    status_class: statusClass(task.status),
    suffix_text: (task.expected_tag_suffixes || []).join('、'),
    can_outbound: task.status === 'PENDING',
    batch_text: (task.pallets || [])[0]?.batch_no || '—',
    outbound_at_text: task.confirmation
      ? formatBeijing(task.confirmation.outbound_at)
      : '',
  }));
  const handovers = (data.handovers || []).map((item) => ({
    ...item,
    time_text: formatBeijing(item.received_at),
    has_photo: Boolean(item.photo && item.photo.photo_id),
    local_path: '',
  }));
  return { ...data, order: { ...data.order, loading }, tasks, handovers };
}

// The handover endpoint only accepts multipart/form-data (it answers 415 to
// JSON and form-urlencoded), yet D-36 makes the reply-slip photo optional and
// `wx.uploadFile` cannot send a file-less multipart body. So the photo branch
// keeps using wx.uploadFile, and the photo-less branch assembles the multipart
// body itself and posts those bytes with wx.request.
function utf8Bytes(text) {
  const bytes = [];
  for (const character of text) {
    const code = character.codePointAt(0);
    if (code < 0x80) {
      bytes.push(code);
    } else if (code < 0x800) {
      bytes.push(0xc0 | (code >> 6), 0x80 | (code & 0x3f));
    } else if (code < 0x10000) {
      bytes.push(
        0xe0 | (code >> 12),
        0x80 | ((code >> 6) & 0x3f),
        0x80 | (code & 0x3f),
      );
    } else {
      bytes.push(
        0xf0 | (code >> 18),
        0x80 | ((code >> 12) & 0x3f),
        0x80 | ((code >> 6) & 0x3f),
        0x80 | (code & 0x3f),
      );
    }
  }
  return new Uint8Array(bytes);
}

function handoverMultipart(fields) {
  const boundary = `wxhandover${Date.now().toString(16)}${Math.random().toString(16).slice(2)}`;
  const lines = [];
  Object.keys(fields).forEach((name) => {
    lines.push(
      `--${boundary}`,
      `Content-Disposition: form-data; name="${name}"`,
      '',
      fields[name],
    );
  });
  lines.push(`--${boundary}--`, '');
  return { boundary, body: utf8Bytes(lines.join('\r\n')).buffer };
}

function handoverErrorMessage(error) {
  const statusCode = error.statusCode || 0;
  const message = error.message || '';
  if (statusCode === 409) return '单据未装车，刷新后重试';
  if (statusCode === 413) return '回单照片超过 10 MB，请压缩后重拍';
  if (statusCode === 415) {
    if (message.includes('分辨率')) return '回单照片分辨率过大，请压缩后重拍';
    if (message.includes('仅支持')) return '回单照片只支持 JPEG、PNG 或 WebP';
    return '回单照片无法解析，请重拍或换一张';
  }
  if (statusCode === 403) return '当前账号没有签收权限，请联系主管';
  if (statusCode === 404) return '出库单不存在，刷新后重试';
  if (statusCode === 400) return '签收信息不完整，请检查后重试';
  if (statusCode === 0) return '网络连接失败，请检查网络后重试';
  return '登记签收失败，请稍后重试';
}

Page({
  data: {
    session: null,
    warehouseId: 1,
    orders: [],
    selectedOrder: null,
    selectedOrderId: '',
    filter: 'pending',
    visibleTasks: [],
    busy: false,
    loadingUncertain: false,
    loading: false,
    canHandover: false,
    latestHandoverText: '',
    handoverVisible: false,
    handoverReceivedBy: '',
    handoverNote: '',
    handoverPhotoPath: '',
    handoverError: '',
    handoverBusy: false,
  },

  onLoad() {
    const session = requireSession();
    if (!session) return;
    this.setData({ session, warehouseId: session.warehouseId });
  },

  onShow() {
    if (!this.data.session) return;
    this.loadOrders();
  },

  onPullDownRefresh() {
    this.loadOrders().finally(() => wx.stopPullDownRefresh());
  },

  async loadOrders() {
    this.setData({ loading: true });
    try {
      const data = await request({
        path: `/shipyard/outbound/mobile/orders?warehouse_id=${this.data.warehouseId}`,
      });
      const orders = (data.orders || []).map((item) => ({
        ...item,
        status_label: STATUS_LABELS[item.status] || item.status,
        status_class: statusClass(item.status),
        progress_text: `${numberText(item.total_fulfilled_quantity)} / ${numberText(item.total_required_quantity)}`,
      }));
      this.setData({ orders });
      if (this.data.selectedOrder) {
        await this.openOrder(this.data.selectedOrder.order.outbound_order_id);
      } else {
        const actionable = orders.filter((item) => (
          Number(item.pending_task_count || 0) > 0
          || ['PENDING', 'IN_PROGRESS', 'PARTIAL'].includes(item.status)
        ));
        if (actionable.length === 1) {
          await this.openOrder(actionable[0].outbound_order_id);
        }
      }
    } catch (error) {
      wx.showToast({ title: error.message, icon: 'none' });
    } finally {
      this.setData({ loading: false });
    }
  },

  async openOrder(orderId) {
    this.setData({ busy: true });
    try {
      const data = await request({
        path: `/shipyard/outbound/mobile/orders/${orderId}`,
      });
      const selectedOrder = decorateDetail(data);
      const { handovers } = selectedOrder;
      const latestHandoverText = handovers.length
        ? `已签收：${handovers[0].received_by} · ${handovers[0].time_text}`
        : '';
      const loadingScope = loadingSubmissionScope(
        this.data.session,
        data.order.outbound_order_id,
      );
      let loadingUncertain = this.data.loadingUncertain;
      if (data.order.status === 'LOADED') {
        loadingUncertain = false;
        clearSubmissionKey(loadingScope);
      } else if (data.order.status === 'OUTBOUND') {
        loadingUncertain = hasSubmissionKey(loadingScope);
      }
      this.setData({
        selectedOrder,
        selectedOrderId: selectedOrder.order.outbound_order_id,
        loadingUncertain,
        canHandover: canRecordHandover(this.data.session)
          && data.order.status === 'LOADED',
        latestHandoverText,
      });
      this.downloadHandoverPhotos(handovers);
      this.applyFilter(this.data.filter, selectedOrder);
    } catch (error) {
      wx.showToast({ title: error.message, icon: 'none' });
    } finally {
      this.setData({ busy: false });
    }
  },

  onOrderTap(event) {
    this.openOrder(event.currentTarget.dataset.id);
  },

  setFilter(event) {
    const filter = event.currentTarget.dataset.filter;
    this.setData({ filter });
    this.applyFilter(filter, this.data.selectedOrder);
  },

  applyFilter(filter, order) {
    if (!order) {
      this.setData({ visibleTasks: [] });
      return;
    }
    const visibleTasks = (order.tasks || []).filter((task) => {
      if (filter === 'pending') return task.status === 'PENDING';
      if (filter === 'outbound') return task.status !== 'PENDING';
      return true;
    });
    this.setData({ visibleTasks });
  },

  openTask(event) {
    const taskId = event.currentTarget.dataset.id;
    const orderId = this.data.selectedOrder.order.outbound_order_id;
    wx.navigateTo({
      url: `/pages/outbound/task?taskId=${taskId}&orderId=${orderId}`,
    });
  },

  // Reply-slip photos are served by an authenticated endpoint, and <image>
  // cannot send an Authorization header: download each photo once and keep the
  // temporary path for the thumbnail and the preview.
  async downloadHandoverPhotos(handovers) {
    const session = this.data.session;
    const pending = (handovers || []).filter(
      (item) => item.photo && item.photo.photo_id,
    );
    if (!pending.length) return;
    const paths = {};
    for (const item of pending) {
      try {
        const result = await new Promise((resolve, reject) => {
          wx.downloadFile({
            url: `${getApiBase()}/shipyard/outbound/photos/${item.photo.photo_id}`,
            header: session ? { Authorization: `Bearer ${session.token}` } : {},
            success: resolve,
            fail: reject,
          });
        });
        if (result.statusCode === 200 && result.tempFilePath) {
          paths[item.handover_id] = result.tempFilePath;
        }
      } catch {
        // A missing thumbnail must not hide the record itself.
      }
    }
    const order = this.data.selectedOrder;
    if (!order || !Object.keys(paths).length) return;
    this.setData({
      selectedOrder: {
        ...order,
        handovers: order.handovers.map((item) => (
          paths[item.handover_id]
            ? { ...item, local_path: paths[item.handover_id] }
            : item
        )),
      },
    });
  },

  openHandover() {
    const order = this.data.selectedOrder;
    if (!order || !this.data.canHandover || this.data.handoverBusy) return;
    this.setData({
      handoverVisible: true,
      handoverReceivedBy: '',
      handoverNote: '',
      handoverPhotoPath: '',
      handoverError: '',
    });
  },

  closeHandover() {
    if (this.data.handoverBusy) return;
    this.setData({
      handoverVisible: false,
      handoverReceivedBy: '',
      handoverNote: '',
      handoverPhotoPath: '',
      handoverError: '',
    });
  },

  onReceivedByInput(event) {
    this.setData({ handoverReceivedBy: event.detail.value, handoverError: '' });
  },

  onNoteInput(event) {
    this.setData({ handoverNote: event.detail.value, handoverError: '' });
  },

  async chooseHandoverPhoto() {
    if (this.data.handoverBusy) return;
    try {
      const media = await wx.chooseMedia({
        count: 1,
        mediaType: ['image'],
        sourceType: ['camera', 'album'],
        sizeType: ['compressed'],
      });
      const filePath = media.tempFiles[0].tempFilePath;
      this.setData({ handoverPhotoPath: filePath, handoverError: '' });
    } catch (error) {
      if (error.errMsg && error.errMsg.includes('cancel')) return;
      this.setData({ handoverError: '选择照片失败，请重试' });
    }
  },

  clearHandoverPhoto() {
    if (this.data.handoverBusy) return;
    this.setData({ handoverPhotoPath: '' });
  },

  // Back-filling a signature is deliberately not idempotent (D-36: every call
  // adds a new record), so there is no submission key here. Repeats are
  // prevented by the busy flag plus the one-shot layer instead.
  async submitHandover() {
    const order = this.data.selectedOrder;
    if (!order || this.data.handoverBusy) return;
    const receivedBy = (this.data.handoverReceivedBy || '').trim();
    const note = (this.data.handoverNote || '').trim();
    if (!receivedBy) {
      this.setData({ handoverError: '请填写签收人姓名' });
      return;
    }
    if (receivedBy.length > 100) {
      this.setData({ handoverError: '签收人姓名最多 100 个字，请缩短后重试' });
      return;
    }
    if (note.length > 500) {
      this.setData({ handoverError: '备注最多 500 个字，请缩短后重试' });
      return;
    }
    const fields = { received_by: receivedBy };
    if (note) fields.note = note;
    const orderId = order.order.outbound_order_id;
    const path = `/shipyard/outbound/orders/${orderId}/handovers`;
    this.setData({ handoverBusy: true, handoverError: '' });
    try {
      if (this.data.handoverPhotoPath) {
        await upload({
          path,
          filePath: this.data.handoverPhotoPath,
          formData: fields,
          timeout: 45000,
        });
      } else {
        const { boundary, body } = handoverMultipart(fields);
        await request({
          path,
          method: 'POST',
          header: { 'content-type': `multipart/form-data; boundary=${boundary}` },
          data: body,
          timeout: 45000,
        });
      }
      this.setData({
        handoverVisible: false,
        handoverReceivedBy: '',
        handoverNote: '',
        handoverPhotoPath: '',
      });
      wx.showToast({ title: '已登记签收', icon: 'success' });
      await this.openOrder(orderId);
      await this.loadOrders();
    } catch (error) {
      this.setData({ handoverError: handoverErrorMessage(error) });
    } finally {
      this.setData({ handoverBusy: false });
    }
  },

  previewHandoverPhoto(event) {
    const handoverId = event.currentTarget.dataset.id;
    const order = this.data.selectedOrder;
    if (!order) return;
    const record = (order.handovers || []).find(
      (item) => item.handover_id === handoverId,
    );
    if (!record || !record.local_path) return;
    wx.previewImage({ current: record.local_path, urls: [record.local_path] });
  },

  confirmLoading() {
    const order = this.data.selectedOrder;
    if (!order || order.order.status !== 'OUTBOUND') return;
    const submissionScope = loadingSubmissionScope(
      this.data.session,
      order.order.outbound_order_id,
    );
    wx.showModal({
      title: this.data.loadingUncertain ? '重试确认整单装车' : '确认整单装车',
      content: '',
      editable: true,
      placeholderText: '可填写车辆、司机或交接备注',
      confirmText: '确认装车',
      success: async (result) => {
        if (!result.confirm) return;
        const submissionKey = getOrCreateSubmissionKey(
          submissionScope,
          'loading',
        );
        this.setData({ busy: true });
        try {
          const data = await request({
            path: `/shipyard/outbound/orders/${order.order.outbound_order_id}/loading`,
            method: 'POST',
            data: {
              idempotency_key: submissionKey,
              client_device_id: `wx-${this.data.session.user.username}`,
              notes: result.content || '',
            },
          });
          clearSubmissionKey(submissionScope);
          wx.showToast({ title: '装车已确认', icon: 'success' });
          const selectedOrder = decorateDetail(data);
          const { handovers } = selectedOrder;
          this.setData({
            selectedOrder,
            selectedOrderId: data.order.outbound_order_id,
            loadingUncertain: false,
            canHandover: canRecordHandover(this.data.session)
              && data.order.status === 'LOADED',
            latestHandoverText: handovers.length
              ? `已签收：${handovers[0].received_by} · ${handovers[0].time_text}`
              : '',
          });
          this.downloadHandoverPhotos(handovers);
          await this.loadOrders();
        } catch (error) {
          if (isAmbiguousSubmissionError(error)) {
            this.setData({ loadingUncertain: true });
            wx.showModal({
              title: '装车结果未确认',
              content: '网络中断或服务暂不可用，装车可能已经完成。请再次点击确认装车，系统会复用同一提交编号。',
              showCancel: false,
            });
          } else if (error.statusCode === 409) {
            clearSubmissionKey(submissionScope);
            this.setData({ loadingUncertain: false });
            await this.loadOrders();
            wx.showModal({
              title: '状态已更新',
              content: '出库单状态已经变化，已刷新最新装车信息。',
              showCancel: false,
            });
          } else {
            clearSubmissionKey(submissionScope);
            this.setData({ loadingUncertain: false });
            wx.showToast({ title: error.message, icon: 'none' });
          }
        } finally {
          this.setData({ busy: false });
        }
      },
    });
  },
});
