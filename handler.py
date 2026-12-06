import math
import json
import hmac
import hashlib
import re
import datetime
import decimal
import statistics
from urllib.parse import urlencode

# --- Domain Constants ---
ICMS_ALIQUOTA = decimal.Decimal('0.18')  # 18% typical ICMS
SIMPLES_NACIONAL_ALIQUOTA = decimal.Decimal('0.06')  # 6% Simples Nacional
FRETE_PADRAO = decimal.Decimal('20.00')  # Default shipping cost (BRL)
MARKETPLACE_FEES = {
    'Mercado Livre': decimal.Decimal('0.16'),  # 16%
    'Shopee': decimal.Decimal('0.12'),        # 12%
    'B2W': decimal.Decimal('0.14'),           # 14%
}
NCM_CEST_CFOP = {
    '61091000': ('28.038.00', '5102'),
    '62034200': ('28.038.00', '5102'),
}

# --- Helper Functions ---

def validate_cnpj(cnpj: str) -> bool:
    """
    Validates a Brazilian CNPJ using mod-11 checksum.
    """
    cnpj = re.sub(r'\D', '', cnpj)
    if len(cnpj) != 14:
        return False

    def calc_digit(cnpj, digit):
        if digit == 1:
            weights = [5,4,3,2,9,8,7,6,5,4,3,2]
            num = cnpj[:12]
        else:
            weights = [6,5,4,3,2,9,8,7,6,5,4,3,2]
            num = cnpj[:13]
        s = sum(int(n)*w for n, w in zip(num, weights))
        r = s % 11
        return '0' if r < 2 else str(11 - r)

    return cnpj[-2:] == calc_digit(cnpj, 1) + calc_digit(cnpj, 2)

def crc16_ccitt(data: bytes) -> int:
    """
    Computes CRC16-CCITT (0xFFFF) for BRCode/PIX.
    """
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            if (crc & 0x8000):
                crc = (crc << 1) ^ 0x1021
            else:
                crc <<= 1
            crc &= 0xFFFF
    return crc

def calculate_compound_interest(principal: decimal.Decimal, rate: decimal.Decimal, periods: int) -> decimal.Decimal:
    """
    Compound interest calculation for fines/juros.
    """
    return principal * ((1 + rate) ** periods)

def calculate_marketplace_fee(amount: decimal.Decimal, channel: str) -> decimal.Decimal:
    """
    Calculates marketplace fee for a given channel.
    """
    fee_pct = MARKETPLACE_FEES.get(channel, decimal.Decimal('0.15'))
    return (amount * fee_pct).quantize(decimal.Decimal('0.01'))

def calculate_icms(amount: decimal.Decimal) -> decimal.Decimal:
    """
    Calculates ICMS tax.
    """
    return (amount * ICMS_ALIQUOTA).quantize(decimal.Decimal('0.01'))

def calculate_simples_nacional(amount: decimal.Decimal) -> decimal.Decimal:
    """
    Calculates Simples Nacional tax.
    """
    return (amount * SIMPLES_NACIONAL_ALIQUOTA).quantize(decimal.Decimal('0.01'))

def audit_ncm_cest_cfop(ncm: str) -> dict:
    """
    Audits NCM/CEST/CFOP compliance.
    """
    cest_cfop = NCM_CEST_CFOP.get(ncm)
    return {
        'ncm': ncm,
        'cest': cest_cfop[0] if cest_cfop else None,
        'cfop': cest_cfop[1] if cest_cfop else None,
        'compliant': cest_cfop is not None
    }

def hmac_verify(secret: str, message: str, signature: str) -> bool:
    """
    Verifies HMAC-SHA256 signature.
    """
    mac = hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(mac, signature)

def calculate_sla_cohort(lead_time_days: int, is_seasonal: bool) -> dict:
    """
    Calculates SLA and cohort risk for fulfillment.
    """
    base_sla = 2 if is_seasonal else 1
    risk = 0.15 if is_seasonal else 0.07
    return {
        'sla_days': lead_time_days + base_sla,
        'cohort_risk': risk
    }

def get_bling_api_client(tenant_ctx: dict):
    """
    Returns a Bling API client if access_token is present.
    """
    access_token = tenant_ctx.get('access_token')
    if not access_token:
        return None
    import httpx
    class BlingAPI:
        def __init__(self, token):
            self.token = token
            self.base_url = 'https://www.bling.com.br/Api/v3/'
            self.headers = {'Authorization': f'Bearer {self.token}'}
        def get_product(self, product_id):
            url = f'{self.base_url}produtos/{product_id}'
            r = httpx.get(url, headers=self.headers)
            return r.json()
        def patch_stock(self, product_id, quantity):
            url = f'{self.base_url}produtos/{product_id}/estoque'
            data = {'quantidade': quantity}
            r = httpx.patch(url, headers=self.headers, json=data)
            return r.json()
    return BlingAPI(access_token)

# --- Core Actions ---

def reserve_stock_multi_channel(payload: dict, tenant_ctx: dict) -> dict:
    """
    Reserves stock for a product across multiple channels, considering safety stock and SLA.
    """
    product_id = str(payload['product_id'])
    requested_quantity = int(payload['requested_quantity'])
    channel = str(payload['channel'])
    current_stock = int(payload['current_stock'])
    lead_time_days = int(payload.get('lead_time_days', 2))
    is_seasonal = bool(payload.get('is_seasonal', False))

    sla_info = calculate_sla_cohort(lead_time_days, is_seasonal)
    safety_stock = math.ceil(current_stock * (0.10 if is_seasonal else 0.05))
    available_for_reservation = max(current_stock - safety_stock, 0)
    reserved_quantity = min(requested_quantity, available_for_reservation)
    status = 'reserved' if reserved_quantity == requested_quantity else 'partial' if reserved_quantity > 0 else 'unavailable'

    # Optionally sync with Bling API
    api_client = get_bling_api_client(tenant_ctx)
    bling_sync = None
    if api_client:
        bling_sync = api_client.patch_stock(product_id, current_stock - reserved_quantity)

    return {
        'product_id': product_id,
        'requested_quantity': requested_quantity,
        'reserved_quantity': reserved_quantity,
        'channel': channel,
        'current_stock': current_stock,
        'safety_stock': safety_stock,
        'available_for_reservation': available_for_reservation,
        'sla_days': sla_info['sla_days'],
        'cohort_risk': sla_info['cohort_risk'],
        'status': status,
        'bling_sync': bling_sync,
    }

def audit_inventory_levels(payload: dict, tenant_ctx: dict) -> dict:
    """
    Audits inventory for fiscal and stock compliance.
    """
    product_id = str(payload['product_id'])
    ncm = str(payload.get('ncm', '61091000'))
    cnpj = str(payload.get('cnpj', '00000000000191'))
    current_stock = int(payload['current_stock'])
    audit_ncm = audit_ncm_cest_cfop(ncm)
    cnpj_valid = validate_cnpj(cnpj)
    stock_alert = current_stock < 5
    status = 'ok' if audit_ncm['compliant'] and cnpj_valid and not stock_alert else 'attention'

    return {
        'product_id': product_id,
        'ncm_audit': audit_ncm,
        'cnpj_valid': cnpj_valid,
        'current_stock': current_stock,
        'stock_alert': stock_alert,
        'status': status,
    }

def calculate_fulfillment_costs(payload: dict, tenant_ctx: dict) -> dict:
    """
    Calculates fulfillment costs, taxes, fees, and net margin for an order.
    """
    product_id = str(payload['product_id'])
    channel = str(payload['channel'])
    requested_quantity = int(payload['requested_quantity'])
    unit_price = decimal.Decimal(str(payload.get('unit_price', '100.00')))
    shipping_cost = decimal.Decimal(str(payload.get('shipping_cost', FRETE_PADRAO)))

    gross = unit_price * requested_quantity

    # If requested_quantity is zero, all costs and margin must be zero, but shipping cost is only incurred if quantity > 0
    if requested_quantity == 0:
        tarifa = decimal.Decimal('0.00')
        icms = decimal.Decimal('0.00')
        simples = decimal.Decimal('0.00')
        net = decimal.Decimal('0.00')
        margin_percent = '0.00'
    else:
        tarifa = calculate_marketplace_fee(gross, channel)
        icms = calculate_icms(gross)
        simples = calculate_simples_nacional(gross)
        net = gross - tarifa - icms - simples - shipping_cost
        margin_percent = str((net / gross * 100).quantize(decimal.Decimal('0.01'))) if gross > 0 else '0.00'

    return {
        'product_id': product_id,
        'channel': channel,
        'requested_quantity': requested_quantity,
        'unit_price': str(unit_price),
        'gross': str(gross),
        'marketplace_fee': str(tarifa),
        'icms': str(icms),
        'simples_nacional': str(simples),
        'shipping_cost': str(shipping_cost) if requested_quantity > 0 else '0.00',
        'net_margin': str(net),
        'margin_percent': margin_percent,
        'status': 'ok' if net > 0 else 'warning'
    }

# --- Main Action Dispatcher ---

def execute_action(action: str, payload: dict, tenant_ctx: dict) -> dict:
    """
    Dispatches supported actions with strict type validation.
    """
    if not isinstance(payload, dict):
        raise ValueError("Payload must be a dict")
    if action == "reserve_stock_multi_channel":
        return reserve_stock_multi_channel(payload, tenant_ctx)
    elif action == "audit_inventory_levels":
        return audit_inventory_levels(payload, tenant_ctx)
    elif action == "calculate_fulfillment_costs":
        return calculate_fulfillment_costs(payload, tenant_ctx)
    else:
        return {
            'status': 'error',
            'message': f"Unknown action: {action}",
            'supported_actions': [
                "reserve_stock_multi_channel",
                "audit_inventory_levels",
                "calculate_fulfillment_costs"
            ]
        }

# --- Webhook Handler ---

def handle_webhook(event_type: str, payload: dict, tenant_ctx: dict) -> dict:
    """
    Classifies and handles Bling webhook events with deterministic action output.
    """
    event_type = event_type.lower()
    result = {'handled': True, 'event_type': event_type}

    if event_type in ('invoice.payment_failed', 'payment_overdue'):
        audit = audit_inventory_levels(payload, tenant_ctx)
        result.update({'action': 'audit_inventory_levels', **audit})
    elif event_type in ('orders/paid', 'order.created'):
        reserve = reserve_stock_multi_channel(payload, tenant_ctx)
        result.update({'action': 'reserve_stock_multi_channel', **reserve})
    elif event_type == 'order.fulfilled':
        costs = calculate_fulfillment_costs(payload, tenant_ctx)
        result.update({'action': 'calculate_fulfillment_costs', **costs})
    else:
        result.update({'handled': False, 'message': 'Event not recognized'})
    return result