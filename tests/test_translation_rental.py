"""Renting to customers and renting from providers are opposite directions."""

import pytest

from src.processors.translation_guard import translation_errors
from src.processors.translator import _instruction

CHIPS = "The CEO said Nvidia may rent chips to some customers instead of selling them."
RENTAL = "CEO 表示，Nvidia 可能会向部分客户出租芯片，而不是出售芯片。"
COMPUTE = "Microsoft is renting AI computing from U.S. data centers to Chinese firms."


@pytest.mark.parametrize("contrast", ["而不是", "而非", "而不", "而并非"])
def test_negative_translation_of_instead_of(contrast):
    assert not translation_errors(CHIPS, RENTAL.replace("而不是", contrast))


@pytest.mark.parametrize("bad", [
    RENTAL.replace("出租", "租用"), RENTAL.replace("部分", "全部"),
    RENTAL.replace("而不是", "同时"), RENTAL.replace("出售", "购买"),
    RENTAL.replace("出租芯片，而不是出售", "出售芯片，而不是出租"),
    RENTAL.replace("可能会", "已经"), RENTAL.replace("出租", "不出租"),
    RENTAL.replace("Nvidia", "Tesla"),
])
def test_rental_direction_scope_and_outlook_must_survive(bad):
    assert translation_errors(CHIPS, bad)


def test_lease_between_companies_needs_direction():
    assert not translation_errors(COMPUTE, "微软正在向中国企业出租来自美国数据中心的 AI 算力。")
    assert "rental_direction" in translation_errors(COMPUTE, "微软从美国数据中心租用 AI 算力提供给中国企业。")
    assert "出租" in _instruction([COMPUTE])
    tenant = "Microsoft is renting AI computing from U.S. data centers."
    assert not translation_errors(tenant, "微软正在从美国数据中心租用 AI 算力。")
    assert "出租" not in _instruction([tenant])


def test_no_negative_license_for_an_unrelated_statement():
    assert translation_errors(CHIPS + " Demand is strong.", RENTAL + "需求并不强劲，销售没有增长。")


def test_a_purpose_clause_does_not_make_a_tenant_the_lessor():
    tenant = "Microsoft is renting space to serve more customers."
    assert "出租" not in _instruction([tenant])
    assert not translation_errors(tenant, "微软正在租用场地以服务更多客户。")
