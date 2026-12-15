import { request } from '@playwright/test';
import { randomUUID } from 'node:crypto';
import { ACCOUNTS, DEFAULT_PASSWORD } from './fixtures.js';

// B74/B75: HTTP-only fixtures and read-back helpers for the admin specs.
// Nothing here touches the database; all writes go through the same public
// API the UI uses. run.ps1 restores the dev database after the run.
const BASE_URL = process.env.E2E_BASE_URL || 'http://127.0.0.1:8090';
const WAREHOUSE_ID = 1;
const DEFAULT_ROLE = 'manager';
const PASSWORD = process.env.E2E_PASSWORD || DEFAULT_PASSWORD;
// B74 deviation: the dev warehouse has no QUARANTINE zone/bin, so the
// quarantine chain seeds one through the admin warehouse API. The manager
// account (used for every business write) has no "zones" permission. run.ps1
// restores the database, so the zone/bin disappear with the test data.
const ADMIN_USERNAME = process.env.E2E_ADMIN_USERNAME || ACCOUNTS.admin;
const ADMIN_PASSWORD = process.env.E2E_ADMIN_PASSWORD || PASSWORD;

function usernameFor(roleOrUsername) {
  if (roleOrUsername === DEFAULT_ROLE && process.env.E2E_USERNAME) {
    return process.env.E2E_USERNAME;
  }
  return ACCOUNTS[roleOrUsername] || roleOrUsername;
}

// Real 1x1 RGBA PNG (IHDR + IDAT + IEND), same fixture as
// api/tests/shipyard/helpers.py. The old magic+IHDR stub is rejected by the
// B62 decodable-image check with 415 unsupported_file_type.
const PNG_BYTES = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGM4ISf3HwAEugIEPlcfxwAAAABJRU5ErkJggg==',
  'base64',
);

const PHOTO_KINDS = ['PALLET', 'AREA', 'EXCEPTION'];

function key(prefix) {
  return `e2e-b74-${prefix}-${randomUUID()}`;
}

async function bodyOf(response, label) {
  const text = await response.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = null;
  }
  if (!response.ok()) {
    throw new Error(`${label}: HTTP ${response.status()} ${text.slice(0, 400)}`);
  }
  return data;
}

async function loginContext(context, username, password) {
  const loginResponse = await context.post('/api/auth/login', {
    data: { username, password },
  });
  await bodyOf(loginResponse, 'API 登录');
  const state = await context.storageState();
  const csrf = (state.cookies || []).find(
    (cookie) => cookie.name === 'sentry_csrf',
  )?.value;
  if (!csrf) throw new Error('API 登录后没有拿到 sentry_csrf');
  return { 'X-CSRF-Token': csrf };
}

/**
 * Create an authenticated API context using the same cookie + CSRF flow as
 * the admin SPA. The returned object is disposed with `dispose()`.
 */
export async function createApi(roleOrUsername = DEFAULT_ROLE) {
  const username = usernameFor(roleOrUsername);
  const context = await request.newContext({ baseURL: BASE_URL });
  try {
    const csrfHeaders = await loginContext(context, username, PASSWORD);

    async function getJson(path, label = `GET ${path}`) {
      const response = await context.get(`/api${path}`);
      return bodyOf(response, label);
    }

    async function postJson(path, data, label = `POST ${path}`) {
      const response = await context.post(`/api${path}`, {
        data,
        headers: csrfHeaders,
      });
      return bodyOf(response, label);
    }

    async function rawResult(response) {
      const text = await response.text();
      let body = null;
      try {
        body = text ? JSON.parse(text) : null;
      } catch {
        body = null;
      }
      return { status: response.status(), ok: response.ok(), body, text };
    }

    // B75: raw request helpers keep the HTTP status available so permission
    // tests can assert 403 without bodyOf throwing.
    async function rawGet(path) {
      const response = await context.get(`/api${path}`);
      return rawResult(response);
    }

    async function rawPost(path, data) {
      const response = await context.post(`/api${path}`, {
        data,
        headers: csrfHeaders,
      });
      return rawResult(response);
    }

    async function postPhoto(path, fields, label) {
      const response = await context.post(`/api${path}`, {
        headers: csrfHeaders,
        multipart: {
          ...fields,
          file: {
            name: `b74-${fields.photo_kind.toLowerCase()}-${fields.tag_suffix}.png`,
            mimeType: 'image/png',
            buffer: PNG_BYTES,
          },
        },
      });
      return bodyOf(response, label);
    }

    async function listTickets(params = {}) {
      const query = new URLSearchParams({
        warehouse_id: String(WAREHOUSE_ID),
        limit: '100',
        ...params,
      });
      return getJson(`/shipyard/inventory/tickets?${query.toString()}`);
    }

    async function getTicket(ticketId) {
      return getJson(
        `/shipyard/inventory/tickets/${ticketId}?warehouse_id=${WAREHOUSE_ID}`,
      );
    }

    async function findTicketByNo(ticketNo) {
      const data = await listTickets({ q: ticketNo });
      return (data.items || []).find((row) => row.ticket_no === ticketNo) || null;
    }

    async function getOrder(orderId) {
      return getJson(`/shipyard/outbound/orders/${orderId}`);
    }

    async function reversalsForTask(taskId) {
      const data = await getJson(
        `/shipyard/outbound/reversals?warehouse_id=${WAREHOUSE_ID}`
          + '&limit=200&offset=0',
      );
      return (data.items || []).filter((row) => row.task_id === taskId);
    }

    async function activeBinding(shipNo) {
      const query = new URLSearchParams({
        ship_no: shipNo || '',
        active_only: 'true',
      });
      const data = await getJson(`/shipyard/bindings?${query.toString()}`);
      const rows = (data.bindings || []).filter(
        (row) => row.status === 'ACTIVE',
      );
      return rows.length === 1 ? rows[0] : null;
    }

    // Build a LOADED order for one IN_STOCK ticket: manual manifest → confirm
    // → three exception photos per pallet → task confirm (all exceptions) →
    // loading. Mirrors tools/e2e_shipyard_smoke.py stage C.
    async function createLoadedOrder(ticketId) {
      const ticket = await getTicket(ticketId);
      if (ticket.status !== 'IN_STOCK') {
        throw new Error(`票 ${ticket.ticket_no} 不是 IN_STOCK：${ticket.status}`);
      }
      const shipNo = ticket.ship_no || 'B74-SHIP';
      const binding = await activeBinding(shipNo);
      const factoryNo = `CX-B74-${randomUUID().slice(0, 8).toUpperCase()}`;
      const manifest = await postJson(
        '/shipyard/outbound/manual-manifests',
        {
          warehouse_id: WAREHOUSE_ID,
          factory_shipment_no: factoryNo,
          lines: [
            {
              ship_no: shipNo,
              engineering_no: binding?.engineering_no
                || ticket.engineering_no
                || null,
              production_drawing_no: binding?.production_drawing_no
                || ticket.production_drawing_no
                || 'D-B74',
              manufacturer_name: binding?.manufacturer_name
                || ticket.manufacturer_name
                || null,
              material_code: ticket.material_code,
              item_name: ticket.item_name,
              item_spec: ticket.item_spec || null,
              demand_quantity: String(ticket.on_hand_quantity),
              expected_pallet_count: ticket.pallet_count || null,
            },
          ],
        },
        '创建手工出库单',
      );
      const manifestId = manifest.manifest?.manifest_id;
      if (!manifestId) throw new Error('手工出库单没有 manifest_id');

      const confirmed = await postJson(
        `/shipyard/outbound/formal-manifests/${manifestId}/confirm`,
        {},
        '确认正式出库清单',
      );
      const order = confirmed.order || {};
      const task = (confirmed.tasks || []).find(
        (row) => row.ticket_id === ticketId,
      );
      if (!order.outbound_order_id || !task) {
        throw new Error('确认清单后没有拿到该票的出库任务');
      }

      const suffixes = task.expected_tag_suffixes?.length
        ? task.expected_tag_suffixes
        : ticket.tag_suffixes || [];
      if (suffixes.length === 0) {
        throw new Error(`票 ${ticket.ticket_no} 没有托盘后缀`);
      }
      const exceptions = [];
      for (const suffix of suffixes) {
        const photoIds = {};
        for (const kind of PHOTO_KINDS) {
          const upload = await postPhoto(
            `/shipyard/outbound/tasks/${task.task_id}/exception-photos`,
            { photo_kind: kind, tag_suffix: suffix },
            `上传 ${kind} 照片（${suffix}）`,
          );
          const photoId = upload.photo?.photo_id;
          if (!photoId) throw new Error(`上传 ${kind} 照片没有返回 photo_id`);
          photoIds[kind] = photoId;
        }
        exceptions.push({
          tag_suffix: suffix,
          reason: 'B74 E2E：吊牌异常，按全托异常放行',
          physical_photo_id: photoIds.PALLET,
          area_photo_id: photoIds.AREA,
          note_photo_id: photoIds.EXCEPTION,
        });
      }

      await postJson(
        `/shipyard/outbound/tasks/${task.task_id}/confirm`,
        {
          idempotency_key: key('turnover'),
          client_device_id: 'E2E-B74',
          pallets: [],
          exceptions,
        },
        '全托异常放行核销',
      );
      await postJson(
        `/shipyard/outbound/orders/${order.outbound_order_id}/loading`,
        { idempotency_key: key('loading'), notes: 'B74 E2E 装车夹具' },
        '装车确认',
      );
      const detail = await getOrder(order.outbound_order_id);
      if (detail.order?.status !== 'LOADED') {
        throw new Error(`夹具订单未变成 LOADED：${detail.order?.status}`);
      }
      return {
        orderId: order.outbound_order_id,
        orderNo: order.outbound_order_no,
        taskId: task.task_id,
        ticketId,
        ticketNo: ticket.ticket_no,
        tagSuffixes: suffixes,
      };
    }

    async function quarantineTicket(ticketId, quantity = 1, reason = 'B74 E2E 隔离种子') {
      return postJson(
        `/shipyard/inbound/tickets/${ticketId}/quarantine`,
        { quantity, reason },
        '隔离种子',
      );
    }

    async function ensureQuarantineBin() {
      const adminContext = await request.newContext({ baseURL: BASE_URL });
      try {
        const adminHeaders = await loginContext(
          adminContext,
          ADMIN_USERNAME,
          ADMIN_PASSWORD,
        );
        async function adminGet(path) {
          const response = await adminContext.get(`/api${path}`);
          return bodyOf(response, `GET ${path}`);
        }
        async function adminPost(path, data) {
          const response = await adminContext.post(`/api${path}`, {
            data,
            headers: adminHeaders,
          });
          return bodyOf(response, `POST ${path}`);
        }

        const zonesData = await adminGet(
          `/admin/zones?warehouse_id=${WAREHOUSE_ID}&per_page=1000`,
        );
        let zone = (zonesData.zones || []).find(
          (row) => row.zone_type === 'QUARANTINE' && row.is_active !== false,
        );
        if (!zone) {
          zone = await adminPost('/admin/zones', {
            warehouse_id: WAREHOUSE_ID,
            zone_code: `B74Q-${randomUUID().slice(0, 6).toUpperCase()}`,
            zone_name: 'B74 隔离区',
            zone_type: 'QUARANTINE',
          });
        }

        const binsData = await adminGet(
          `/admin/bins?warehouse_id=${WAREHOUSE_ID}&zone_id=${zone.zone_id}`
            + '&per_page=1000',
        );
        let bin = (binsData.bins || []).find((row) => row.is_active !== false);
        if (!bin) {
          const code = `B74Q-${randomUUID().slice(0, 6).toUpperCase()}`;
          bin = await adminPost('/admin/bins', {
            zone_id: zone.zone_id,
            warehouse_id: WAREHOUSE_ID,
            bin_code: code,
            bin_barcode: code,
            bin_type: 'Staging',
          });
        }
        return { zone, bin };
      } finally {
        await adminContext.dispose();
      }
    }

    return {
      dispose: () => context.dispose(),
      listTickets,
      getTicket,
      findTicketByNo,
      getOrder,
      reversalsForTask,
      rawGet,
      rawPost,
      createLoadedOrder,
      quarantineTicket,
      ensureQuarantineBin,
    };
  } catch (error) {
    await context.dispose();
    throw error;
  }
}
