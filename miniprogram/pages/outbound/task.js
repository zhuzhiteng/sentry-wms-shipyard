const { buildOutboundConfirmation } = require('../../utils/payload');
const { request, upload } = require('../../utils/request');
const {
  chooseNextSuffix,
  normalizeSuffix,
} = require('../../utils/pallet');
const { requireSession } = require('../../utils/session');
const {
  clearDraft,
  clearSubmissionKey,
  getOrCreateSubmissionKey,
  isAmbiguousSubmissionError,
  readDraft,
  writeDraft,
} = require('../../utils/workflow');

function outboundDraftScope(session, taskId) {
  return `outbound:${session.user.username}:${taskId}`;
}

function outboundSubmissionScope(session, taskId) {
  return `outbound-submit:${session.user.username}:${taskId}`;
}

// B50: a pallet whose label is missing or damaged can be released on three
// photos plus a reason, but only a supervisor may do it (D-31).
const EXCEPTION_KINDS = ['PALLET', 'AREA', 'EXCEPTION'];
const EXCEPTION_KIND_LABELS = {
  PALLET: '实物照片',
  AREA: '区域照片',
  EXCEPTION: '说明照片',
};
const EXCEPTION_ROLES = ['SHIPYARD_MANAGER', 'ADMIN'];
const EXCEPTION_REASON_LIMIT = 500;
const EXCEPTION_ERROR_TEXT = {
  exception_role_forbidden: '只有主管可以异常放行',
  exception_evidence_invalid: '异常证据不完整，请补齐三张照片',
  outbound_evidence_required: '这一票还没有出库证据，请先拍吊牌或补异常照片',
  outbound_validation_failed: '整票托盘未齐套',
  invalid_photo_kind: '照片类型不正确，请重新拍摄',
  file_too_large: '照片太大，请重拍',
  unsupported_file_type: '照片格式不支持，请重拍',
  unsupported_media_type: '照片格式不支持，请重拍',
};

function canReleaseException(session) {
  const role = session && session.user ? session.user.role : '';
  return EXCEPTION_ROLES.includes(role);
}

function normalizeExceptionReason(value) {
  const text = String(value == null ? '' : value).trim();
  const length = Array.from(text).length;
  if (!length || length > EXCEPTION_REASON_LIMIT) return '';
  return text;
}

function reservedSuffixes(scans, exceptions) {
  return [
    ...scans.map((item) => item.suffix),
    ...exceptions.filter((item) => !item.ready).map((item) => item.suffix),
  ];
}

function exceptionProgress(task, scans, exceptions) {
  const expected = (task && task.expected_tag_suffixes) || [];
  const done = new Set(scans.map((item) => item.suffix));
  const inProgress = new Set();
  exceptions.forEach((item) => {
    if (item.ready) done.add(item.suffix);
    else inProgress.add(item.suffix);
  });
  return {
    can_confirm: expected.length > 0 && done.size === expected.length,
    done_count: done.size,
    pending_suffixes: expected.filter(
      (suffix) => !done.has(suffix) && !inProgress.has(suffix),
    ),
    resumable_exceptions: exceptions.filter((item) => !item.ready),
    ready_exceptions: exceptions.filter((item) => item.ready),
  };
}

function confirmErrorText(error) {
  if (error && EXCEPTION_ERROR_TEXT[error.code]) {
    return EXCEPTION_ERROR_TEXT[error.code];
  }
  return error && error.message ? error.message : '提交失败，请重试';
}

Page({
  data: {
    session: null,
    taskId: '',
    orderId: '',
    task: null,
    order: null,
    scans: [],
    exceptions: [],
    pending_suffixes: [],
    resumable_exceptions: [],
    ready_exceptions: [],
    done_count: 0,
    canReportException: false,
    exceptionBusy: false,
    nextSuffix: '',
    busy: false,
    submitUncertain: false,
    complete: false,
    can_confirm: false,
    suffixPickerVisible: false,
    suffixChoices: [],
    pendingCapture: null,
  },

  onLoad(options) {
    const session = requireSession();
    if (!session) return;
    this.skipDraftPersist = false;
    this.submissionPending = false;
    this.setData({
      session,
      taskId: options.taskId,
      orderId: options.orderId,
      canReportException: canReleaseException(session),
    });
    this.draftScope = outboundDraftScope(session, options.taskId);
    this.pendingDraft = readDraft(this.draftScope);
    this.loadTask();
  },

  onHide() {
    this.persistDraft();
  },

  onUnload() {
    this.persistDraft();
  },

  async loadTask() {
    this.setData({ busy: true });
    try {
      const data = await request({
        path: `/shipyard/outbound/mobile/orders/${this.data.orderId}`,
      });
      const task = (data.tasks || []).find(
        (item) => item.task_id === this.data.taskId,
      );
      if (!task) throw new Error('出库任务不存在');
      const draft = this.pendingDraft;
      this.pendingDraft = null;
      const hadDraft = Boolean(draft && draft.task_id === task.task_id);
      let scans = hadDraft && Array.isArray(draft.scans)
        ? draft.scans
        : this.data.scans;
      let exceptions = hadDraft && Array.isArray(draft.exceptions)
        ? draft.exceptions
        : this.data.exceptions;
      let submitUncertain = hadDraft
        ? Boolean(draft.submit_uncertain || draft.submission_pending)
        : this.data.submitUncertain;
      this.submissionPending = false;
      let pendingCapture = hadDraft ? (draft.pending_capture || null) : null;
      let suffixChoices = hadDraft && Array.isArray(draft.suffix_choices)
        ? draft.suffix_choices
        : [];
      if (task.status === 'OUTBOUND') {
        if (hadDraft) {
          wx.showToast({ title: '该票已完成出库，草稿已清理', icon: 'none' });
        }
        this.skipDraftPersist = true;
        this.submissionPending = false;
        clearDraft(this.draftScope);
        clearSubmissionKey(
          outboundSubmissionScope(this.data.session, task.task_id),
        );
        scans = [];
        exceptions = [];
        submitUncertain = false;
        pendingCapture = null;
        suffixChoices = [];
      } else if (pendingCapture) {
        const completed = new Set(scans.map((item) => item.suffix));
        suffixChoices = suffixChoices.filter((suffix) => !completed.has(suffix));
        if (!suffixChoices.length) pendingCapture = null;
      }
      // B50: a restored draft may predate a task edit, so keep only the
      // exception records that still describe a pallet of this task.
      const expectedSuffixes = new Set(task.expected_tag_suffixes || []);
      const scannedSuffixes = new Set(scans.map((item) => item.suffix));
      exceptions = exceptions.filter(
        (item) => item && item.reason
          && expectedSuffixes.has(item.suffix)
          && !scannedSuffixes.has(item.suffix),
      );
      const nextSuffix = chooseNextSuffix(
        task.expected_tag_suffixes,
        reservedSuffixes(scans, exceptions),
      );
      const decoratedTask = {
        ...task,
        suffix_text: (task.expected_tag_suffixes || []).join('、'),
      };
      this.setData({
        task: decoratedTask,
        order: data,
        nextSuffix,
        scans,
        exceptions,
        submitUncertain,
        pendingCapture,
        suffixChoices,
        suffixPickerVisible: Boolean(pendingCapture && suffixChoices.length),
        ...exceptionProgress(decoratedTask, scans, exceptions),
        complete: (data.tasks || []).every((item) => item.status === 'OUTBOUND'),
      });
    } catch (error) {
      wx.showToast({ title: error.message, icon: 'none' });
    } finally {
      this.setData({ busy: false });
    }
  },

  async captureLabel() {
    const { task, busy, submitUncertain } = this.data;
    if (!task || busy || submitUncertain) return;
    if (task.status !== 'PENDING') {
      wx.showToast({ title: '该票已经完成出库', icon: 'none' });
      return;
    }
    this.setData({ busy: true });
    try {
      const media = await wx.chooseMedia({
        count: 1,
        mediaType: ['image'],
        sourceType: ['camera'],
        sizeType: ['compressed'],
      });
      const filePath = media.tempFiles[0].tempFilePath;
      const result = await upload({
        path: `/shipyard/outbound/tasks/${task.task_id}/label-recognition`,
        filePath,
        timeout: 45000,
      });
      result.localPath = filePath;
      const mismatches = result.mismatches || [];
      const blocking = mismatches.filter((item) => item.field !== 'tag_suffix');
      if (blocking.length) {
        this.showLabelError(result, blocking);
        return;
      }
      const suffix = normalizeSuffix(result.recognized?.tag_suffix);
      if (result.needs_suffix || !suffix) {
        this.openSuffixPicker(result);
        return;
      } else {
        const suffixMismatch = mismatches.find((item) => item.field === 'tag_suffix');
        if (suffixMismatch) {
          this.showLabelError(result, [suffixMismatch]);
          return;
        }
      }
      this.addCapture(result, suffix);
    } catch (error) {
      if (error.errMsg && error.errMsg.includes('cancel')) return;
      this.showLabelError(error.response?.data || {}, [], error.message);
    } finally {
      this.setData({ busy: false });
    }
  },

  openSuffixPicker(result) {
    const completed = new Set([
      ...this.data.scans.map((item) => item.suffix),
      ...(this.data.exceptions || []).map((item) => item.suffix),
    ]);
    const suffixChoices = (this.data.task.expected_tag_suffixes || [])
      .filter((suffix) => !completed.has(suffix));
    if (!suffixChoices.length) {
      this.showLabelError(result, [{
        field: 'pallet_count',
        expected: this.data.task.expected_pallet_count,
        actual: this.data.scans.length,
      }]);
      return;
    }
    this.setData({
      suffixPickerVisible: true,
      suffixChoices,
      pendingCapture: result,
    });
    this.skipDraftPersist = false;
    this.submissionPending = false;
    this.persistDraft();
  },

  selectSuffix(event) {
    const suffix = normalizeSuffix(event.currentTarget.dataset.suffix);
    const pendingCapture = this.data.pendingCapture;
    if (!suffix || !pendingCapture) return;
    if (!(this.data.task.expected_tag_suffixes || []).includes(suffix)) {
      wx.showToast({ title: '该托盘不属于当前整票', icon: 'none' });
      return;
    }
    if (this.data.scans.some((item) => item.suffix === suffix)) {
      wx.showToast({ title: `托盘 ${suffix} 已经拍过`, icon: 'none' });
      return;
    }
    if ((this.data.exceptions || []).some((item) => item.suffix === suffix)) {
      wx.showToast({ title: `托盘 ${suffix} 已按异常流程留证`, icon: 'none' });
      return;
    }
    this.setData({
      suffixPickerVisible: false,
      suffixChoices: [],
      pendingCapture: null,
    });
    this.addCapture(pendingCapture, suffix);
  },

  cancelSuffixPicker() {
    this.setData({
      suffixPickerVisible: false,
      suffixChoices: [],
      pendingCapture: null,
    });
    this.skipDraftPersist = false;
    this.submissionPending = false;
    this.persistDraft();
    wx.showToast({ title: '照片已留证，本次未计入核销', icon: 'none' });
  },

  addCapture(result, suffix) {
    const task = this.data.task;
    if ((this.data.exceptions || []).some(
      (item) => item.suffix === suffix && item.ready,
    )) {
      wx.showToast({
        title: `托盘 ${suffix} 已按异常流程留证`,
        icon: 'none',
      });
      return;
    }
    const scans = [
      ...this.data.scans,
      {
        suffix,
        localPath: result.localPath || '',
        recognition: result.recognition,
        recognized: result.recognized || {},
        photo: result.photo,
        validation: result,
      },
    ];
    // A label that finally scans wins over a half-finished exception record.
    const exceptions = (this.data.exceptions || []).filter(
      (item) => item.suffix !== suffix,
    );
    const nextSuffix = chooseNextSuffix(
      task.expected_tag_suffixes,
      reservedSuffixes(scans, exceptions),
    );
    this.setData({
      scans,
      exceptions,
      nextSuffix,
      ...exceptionProgress(task, scans, exceptions),
    });
    this.skipDraftPersist = false;
    this.submissionPending = false;
    this.persistDraft();
    wx.showToast({ title: `托盘 ${suffix} 识别通过`, icon: 'success' });
  },

  showLabelError(result, mismatches = [], fallback = '') {
    const candidates = result.candidate_tasks || [];
    if (candidates.length) {
      const goToCandidate = (candidate) => {
        wx.redirectTo({
          url: `/pages/outbound/task?taskId=${candidate.task_id}&orderId=${candidate.outbound_order_id}`,
        });
      };
      if (candidates.length === 1) {
        wx.showModal({
          title: '吊牌属于另一票货物',
          content: `照片内容对应任务 ${candidates[0].task_no}。当前任务不能继续核销。`,
          confirmText: '去正确任务',
          cancelText: '留在当前票',
          success: (choice) => {
            if (choice.confirm) goToCandidate(candidates[0]);
          },
        });
        return;
      }
      wx.showActionSheet({
        itemList: candidates.map(
          (item) => `${item.outbound_order_no} · ${item.task_no}`,
        ),
        success: (choice) => {
          const candidate = candidates[choice.tapIndex];
          if (candidate) goToCandidate(candidate);
        },
      });
      return;
    }
    const labels = {
      ship_no: '船号',
      engineering_no: '工程号',
      production_drawing_no: '制作图号',
      material_code: '物料编码',
      item_name: '品名',
      item_spec: '规格',
      label_quantity: '件数',
      tag_suffix: '托盘后缀',
    };
    const details = mismatches.slice(0, 4).map((item) => {
      const label = labels[item.field] || item.field;
      if (item.reason === 'REQUIRED') return `${label}未识别`;
      return `${label}不一致，应为 ${item.expected || '—'}，识别为 ${item.actual || '—'}`;
    }).join('\n');
    if (result.mismatches?.length && !mismatches.length) {
      return this.showLabelError(result, result.mismatches, fallback);
    }
    if (result.matched_task_id && result.matched_outbound_order_id) {
      wx.showModal({
        title: '吊牌属于另一票货物',
        content: `该吊牌对应任务 ${result.matched_task_no || result.matched_task_id}。当前任务不能继续核销。`,
        confirmText: '去正确任务',
        cancelText: '留在当前票',
        success: (choice) => {
          if (!choice.confirm) return;
          wx.redirectTo({
            url: `/pages/outbound/task?taskId=${result.matched_task_id}&orderId=${result.matched_outbound_order_id}`,
          });
        },
      });
      return;
    }
    wx.showModal({
      title: '吊牌未通过',
      content: `${details || fallback || '请调整角度后重拍'}\n\n照片已留证，本次未计入核销。`,
      showCancel: false,
      confirmText: '重拍',
    });
  },

  removeScan(event) {
    if (this.data.submitUncertain) return;
    const suffix = event.currentTarget.dataset.suffix;
    const scans = this.data.scans.filter((item) => item.suffix !== suffix);
    const exceptions = this.data.exceptions || [];
    this.setData({
      scans,
      nextSuffix: chooseNextSuffix(
        this.data.task.expected_tag_suffixes,
        reservedSuffixes(scans, exceptions),
      ),
      ...exceptionProgress(this.data.task, scans, exceptions),
    });
    this.skipDraftPersist = false;
    this.submissionPending = false;
    this.persistDraft();
  },

  previewScanPhoto(event) {
    const localPath = event.currentTarget.dataset.path;
    if (!localPath) return;
    wx.previewImage({
      current: localPath,
      urls: [localPath],
    });
  },

  persistDraft() {
    if (this.skipDraftPersist || !this.draftScope || !this.data.task) return;
    writeDraft(this.draftScope, {
      task_id: this.data.task.task_id,
      order_id: this.data.orderId,
      scans: this.data.scans,
      exceptions: this.data.exceptions,
      pending_capture: this.data.pendingCapture,
      suffix_choices: this.data.suffixChoices,
      submit_uncertain: this.data.submitUncertain,
      submission_pending: Boolean(this.submissionPending),
    });
  },

  askExceptionReason() {
    return new Promise((resolve) => {
      wx.showModal({
        title: '异常放行',
        editable: true,
        placeholderText: '吊牌缺失/破损的原因（1–500 字）',
        confirmText: '下一步拍三张',
        cancelText: '取消',
        success: (choice) => resolve(
          choice && choice.confirm ? (choice.content || '') : null,
        ),
        fail: () => resolve(null),
      });
    });
  },

  applyExceptions(task, exceptions) {
    this.setData({
      exceptions,
      nextSuffix: chooseNextSuffix(
        task.expected_tag_suffixes,
        reservedSuffixes(this.data.scans, exceptions),
      ),
      ...exceptionProgress(task, this.data.scans, exceptions),
    });
  },

  async startException(event) {
    const suffix = event && event.currentTarget
      ? event.currentTarget.dataset.suffix
      : '';
    const { task, session, busy, exceptionBusy, submitUncertain } = this.data;
    if (!suffix || !task || busy || exceptionBusy || submitUncertain) return;
    if (!canReleaseException(session)) {
      wx.showToast({ title: '只有主管可以异常放行', icon: 'none' });
      return;
    }
    if (task.status !== 'PENDING') {
      wx.showToast({ title: '该票已经完成出库', icon: 'none' });
      return;
    }
    if (!(task.expected_tag_suffixes || []).includes(suffix)) return;
    const existing = this.data.exceptions.find(
      (item) => item.suffix === suffix,
    );
    let reason = existing ? existing.reason : '';
    if (!reason) {
      const input = await this.askExceptionReason();
      if (input === null) return;
      reason = normalizeExceptionReason(input);
      if (!reason) {
        wx.showToast({ title: '请填写 1–500 字的异常原因', icon: 'none' });
        return;
      }
    }
    // A retry after a failed upload keeps the photos that already reached the
    // server, so nothing is uploaded twice (B50 draft rule).
    let exceptions = existing
      ? this.data.exceptions.map((item) => (
        item.suffix === suffix ? { ...item, reason } : item
      ))
      : [
        ...this.data.exceptions,
        {
          suffix, reason, photos: {}, photo_count: 0, ready: false,
        },
      ];
    this.applyExceptions(task, exceptions);
    this.skipDraftPersist = false;
    this.submissionPending = false;
    this.persistDraft();
    this.setData({ exceptionBusy: true });
    try {
      for (const kind of EXCEPTION_KINDS) {
        const current = this.data.exceptions.find(
          (item) => item.suffix === suffix,
        );
        if (!current) return;
        if (current.photos[kind]) continue;
        wx.showToast({
          title: `请拍${EXCEPTION_KIND_LABELS[kind]}`,
          icon: 'none',
        });
        const shot = await this.captureExceptionPhoto(suffix, kind);
        if (!shot) return;
        exceptions = this.data.exceptions.map((item) => {
          if (item.suffix !== suffix) return item;
          const photos = { ...item.photos, [kind]: shot };
          return {
            ...item,
            photos,
            photo_count: Object.keys(photos).length,
          };
        });
        this.applyExceptions(task, exceptions);
        this.persistDraft();
      }
      exceptions = this.data.exceptions.map((item) => (
        item.suffix === suffix
          ? { ...item, ready: true, photo_count: EXCEPTION_KINDS.length }
          : item
      ));
      this.applyExceptions(task, exceptions);
      this.persistDraft();
      wx.showToast({ title: `托盘 ${suffix} 已留证`, icon: 'success' });
    } catch (error) {
      this.persistDraft();
      wx.showToast({ title: this.exceptionErrorText(error), icon: 'none' });
    } finally {
      this.setData({ exceptionBusy: false });
    }
  },

  async captureExceptionPhoto(suffix, kind) {
    const task = this.data.task;
    try {
      const media = await wx.chooseMedia({
        count: 1,
        mediaType: ['image'],
        sourceType: ['camera'],
        sizeType: ['compressed'],
      });
      const filePath = media.tempFiles[0].tempFilePath;
      const result = await upload({
        // B49 only enforces "this photo belongs to this pallet" when the
        // suffix is sent, so every exception shot carries it.
        path: `/shipyard/outbound/tasks/${task.task_id}/exception-photos`,
        filePath,
        formData: { photo_kind: kind, tag_suffix: suffix },
        timeout: 45000,
      });
      const photoId = result.photo && result.photo.photo_id;
      if (!photoId) throw new Error('照片未保存，请重拍');
      return { photo_id: photoId, localPath: filePath, photo_kind: kind };
    } catch (error) {
      if (error.errMsg && String(error.errMsg).includes('cancel')) return null;
      throw error;
    }
  },

  exceptionErrorText(error) {
    if (error && (error.networkError || error.statusCode === 0)) {
      return '网络中断，照片未上传，请重试';
    }
    if (error && EXCEPTION_ERROR_TEXT[error.code]) {
      return EXCEPTION_ERROR_TEXT[error.code];
    }
    return '照片上传失败，请重拍';
  },

  removeException(event) {
    if (this.data.submitUncertain) return;
    const suffix = event.currentTarget.dataset.suffix;
    const record = this.data.exceptions.find(
      (item) => item.suffix === suffix,
    );
    if (!record) return;
    const drop = () => {
      const exceptions = this.data.exceptions.filter(
        (item) => item.suffix !== suffix,
      );
      const task = this.data.task;
      this.applyExceptions(task, exceptions);
      this.skipDraftPersist = false;
      this.submissionPending = false;
      this.persistDraft();
      wx.showToast({ title: `托盘 ${suffix} 已撤销异常放行`, icon: 'none' });
    };
    wx.showModal({
      title: '撤销异常放行',
      content: `托盘 ${suffix} 已拍的三张照片不再计入本托，需要重新拍吊牌或留证。`,
      confirmText: '撤销',
      cancelText: '保留',
      success: (choice) => {
        if (choice.confirm) drop();
      },
    });
  },

  async confirmOutbound() {
    const { task, scans, exceptions } = this.data;
    if (!task) return;
    const expected = task.expected_tag_suffixes || [];
    const released = exceptions.filter((item) => item.ready);
    const unfinished = exceptions.filter((item) => !item.ready);
    const done = scans.length + released.length;
    if (done !== expected.length) {
      const missing = Math.max(expected.length - done, 0);
      wx.showToast({
        title: unfinished.length
          ? `整票未齐套，还缺 ${missing} 托，其中 ${unfinished.length} 托待异常放行`
          : `整票未齐套，还缺 ${missing} 托`,
        icon: 'none',
      });
      return;
    }
    const submissionScope = outboundSubmissionScope(
      this.data.session,
      task.task_id,
    );
    const submissionKey = getOrCreateSubmissionKey(
      submissionScope,
      'outbound',
    );
    const body = buildOutboundConfirmation(
      submissionKey,
      scans,
      `wx-${this.data.session.user.username}`,
      released,
    );
    this.skipDraftPersist = false;
    this.submissionPending = true;
    this.setData({ busy: true, submitUncertain: false });
    this.persistDraft();
    try {
      const result = await request({
        path: `/shipyard/outbound/tasks/${task.task_id}/confirm`,
        method: 'POST',
        data: body,
      });
      this.skipDraftPersist = true;
      this.submissionPending = false;
      clearDraft(this.draftScope);
      clearSubmissionKey(submissionScope);
      const exceptionCount = Number(
        result.exception_count || released.length || 0,
      );
      const lines = [
        `扣减 ${result.confirmation.quantity} 件`,
        `区域 ${result.confirmation.location_path_snapshot}`,
        `出库单状态 ${result.order.status}`,
      ];
      if (exceptionCount > 0) lines.push(`异常放行 ${exceptionCount} 托`);
      wx.showModal({
        title: '整票出库完成',
        content: lines.join('\n'),
        showCancel: false,
        success: () => wx.navigateBack(),
      });
    } catch (error) {
      if (isAmbiguousSubmissionError(error)) {
        this.skipDraftPersist = false;
        this.submissionPending = false;
        this.setData({ submitUncertain: true });
        this.persistDraft();
        wx.showModal({
          title: '提交结果未确认',
          content: '网络中断或服务暂不可用，整票可能已经扣库。请重试上次提交，系统不会重复扣库。',
          showCancel: false,
          confirmText: '知道了',
        });
      } else if (error.statusCode === 409) {
        this.skipDraftPersist = true;
        this.submissionPending = false;
        clearDraft(this.draftScope);
        clearSubmissionKey(submissionScope);
        this.setData({ submitUncertain: false });
        await this.loadTask();
        wx.showModal({
          title: '状态已更新',
          content: '该整票状态已经变化，已刷新最新出库信息。',
          showCancel: false,
        });
      } else {
        this.skipDraftPersist = false;
        this.submissionPending = false;
        clearSubmissionKey(submissionScope);
        this.setData({ submitUncertain: false });
        this.persistDraft();
        wx.showToast({ title: confirmErrorText(error), icon: 'none' });
      }
    } finally {
      this.setData({ busy: false });
    }
  },
});
