import pytest
import decimal
from handler import execute_action, handle_webhook

def test_reserve_stock_multi_channel_default_payload():
    payload = {
        "product_id": "12345",
        "requested_quantity": 10,
        "channel": "Mercado Livre",
        "current_stock": 50,
        "lead_time_days": 2,
        "is_seasonal": True
    }
    tenant_ctx = {}
    result = execute_action("reserve_stock_multi_channel", payload, tenant_ctx)
    # Safety stock: ceil(50 * 0.10) = 5
    # Available: 50 - 5 = 45
    # Reserve: min(10, 45) = 10
    assert result['product_id'] == "12345"
    assert result['requested_quantity'] == 10
    assert result['reserved_quantity'] == 10
    assert result['channel'] == "Mercado Livre"
    assert result['current_stock'] == 50
    assert result['safety_stock'] == 5
    assert result['available_for_reservation'] == 45
    assert result['sla_days'] == 4  # lead_time_days + base_sla (2+2)
    assert result['cohort_risk'] == 0.15
    assert result['status'] == 'reserved'
    assert result['bling_sync'] is None

def test_secondary_actions_b2b_edge_cases():
    # Edge case: audit_inventory_levels with invalid CNPJ and low stock
    payload_audit = {
        "product_id": "B2B-001",
        "ncm": "99999999",  # not in NCM_CEST_CFOP
        "cnpj": "12345678000100",  # invalid CNPJ
        "current_stock": 2
    }
    tenant_ctx = {}
    result_audit = execute_action("audit_inventory_levels", payload_audit, tenant_ctx)
    assert result_audit['product_id'] == "B2B-001"
    assert result_audit['ncm_audit']['compliant'] is False
    assert result_audit['ncm_audit']['cest'] is None
    assert result_audit['ncm_audit']['cfop'] is None
    assert result_audit['cnpj_valid'] is False
    assert result_audit['current_stock'] == 2
    assert result_audit['stock_alert'] is True
    assert result_audit['status'] == 'attention'

    # Edge case: calculate_fulfillment_costs with zero quantity
    payload_costs = {
        "product_id": "B2B-002",
        "channel": "Shopee",
        "requested_quantity": 0,
        "unit_price": "250.00",
        "shipping_cost": "50.00"
    }
    result_costs = execute_action("calculate_fulfillment_costs", payload_costs, tenant_ctx)
    assert result_costs['product_id'] == "B2B-002"
    assert result_costs['channel'] == "Shopee"
    assert result_costs['requested_quantity'] == 0
    assert result_costs['unit_price'] == "250.00"
    assert result_costs['gross'] == "0.00"
    assert result_costs['marketplace_fee'] == "0.00"
    assert result_costs['icms'] == "0.00"
    assert result_costs['simples_nacional'] == "0.00"
    assert result_costs['shipping_cost'] == "0.00"
    assert result_costs['net_margin'] == "0.00"
    assert result_costs['margin_percent'] == "0.00"
    assert result_costs['status'] == "warning"

def test_handle_webhook_paid_event():
    payload = {
        "product_id": "99999",
        "requested_quantity": 3,
        "channel": "B2W",
        "current_stock": 20,
        "lead_time_days": 1,
        "is_seasonal": False
    }
    tenant_ctx = {}
    event_type = "orders/paid"
    result = handle_webhook(event_type, payload, tenant_ctx)
    # Should dispatch reserve_stock_multi_channel
    assert result['handled'] is True
    assert result['event_type'] == "orders/paid"
    assert result['action'] == "reserve_stock_multi_channel"
    assert result['product_id'] == "99999"
    assert result['requested_quantity'] == 3
    assert result['reserved_quantity'] == 3
    assert result['channel'] == "B2W"
    assert result['current_stock'] == 20
    # Safety stock: ceil(20*0.05)=1, available=19, reserved=3
    assert result['safety_stock'] == 1
    assert result['available_for_reservation'] == 19
    assert result['sla_days'] == 2  # lead_time_days + base_sla (1+1)
    assert result['cohort_risk'] == 0.07
    assert result['status'] == 'reserved'

def test_boundary_and_invalid_values():
    tenant_ctx = {}

    # Unknown action
    result = execute_action("unknown_action", {}, tenant_ctx)
    assert result['status'] == 'error'
    assert "Unknown action" in result['message']
    assert "reserve_stock_multi_channel" in result['supported_actions']

    # Invalid payload type
    with pytest.raises(ValueError):
        execute_action("reserve_stock_multi_channel", "not a dict", tenant_ctx)

    # reserve_stock_multi_channel: requested_quantity > available
    payload = {
        "product_id": "SKU-OVER",
        "requested_quantity": 100,
        "channel": "Shopee",
        "current_stock": 8,
        "lead_time_days": 3,
        "is_seasonal": False
    }
    result = execute_action("reserve_stock_multi_channel", payload, tenant_ctx)
    # Safety stock: ceil(8*0.05)=1, available=7, reserved=min(100,7)=7
    assert result['reserved_quantity'] == 7
    assert result['status'] == 'partial'
    assert result['available_for_reservation'] == 7

    # handle_webhook: unknown event
    payload = {"product_id": "X"}
    result = handle_webhook("unrecognized_event", payload, tenant_ctx)
    assert result['handled'] is False
    assert result['message'] == "Event not recognized"
    assert result['event_type'] == "unrecognized_event"