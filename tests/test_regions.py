"""Region panels: the global list comes from AWS (SSM public parameters), ESC shows no invented codes."""
import os
import re

import pystache

PERIODIC = os.path.join(os.path.dirname(__file__), '..', 'periodic')
NAMES = {'us-east-1': 'US East (N. Virginia)', 'eu-central-1': 'Europe (Frankfurt)',
         'mx-central-1': 'Mexico (Central)', 'us-gov-west-1': 'AWS GovCloud (US-West)',
         'eusc-de-east-1': 'AWS European Sovereign Cloud (Germany)', 'cn-north-1': 'China (Beijing)'}


class FakeSSM:
    def __init__(self, codes=None, fail=False):
        self.codes, self.fail = codes or list(NAMES), fail

    def get_paginator(self, name):
        if self.fail:
            raise OSError('no network')
        codes = self.codes

        class Pages:
            def paginate(self, Path):
                return [{'Parameters': [{'Value': c} for c in codes]}]
        return Pages()

    def get_parameters(self, Names):
        assert len(Names) <= 10  # SSM limit
        return {'Parameters': [{'Name': n, 'Value': NAMES[n.split('/')[-2]]} for n in Names]}


def test_global_regions_come_from_ssm_sorted_us_first_govcloud_last():
    import lambda_handler as L
    regions = L.load_global_regions(FakeSSM(), min_regions=1)
    codes = [r['code'] for r in regions]
    assert 'eusc-de-east-1' not in codes  # shown on the ESC tab
    assert codes[0] == 'us-east-1' and codes[-1] == 'us-gov-west-1'
    assert {'name': 'Mexico (Central)', 'code': 'mx-central-1'} in regions


def test_global_regions_fall_back_to_snapshot():
    import lambda_handler as L
    assert L.load_global_regions(FakeSSM(fail=True)) == L.GLOBAL_REGIONS_FALLBACK
    assert L.load_global_regions(FakeSSM(codes=['us-east-1'])) == L.GLOBAL_REGIONS_FALLBACK  # implausibly few
    codes = {r['code'] for r in L.GLOBAL_REGIONS_FALLBACK}
    assert {'ap-east-2', 'ap-southeast-5', 'ap-southeast-6', 'ap-southeast-7', 'mx-central-1'} <= codes


def test_esc_local_zones_have_no_invented_codes():
    import lambda_handler as L
    esc = L.load_esc_regions()
    assert esc['available']['regions'] == [{'name': 'Brandenburg, Germany', 'code': 'eusc-de-east-1'}]
    planned = esc['planned']['regions']
    assert [z['name'] for z in planned] == ['Belgium', 'Netherlands', 'Portugal']
    assert all(not z.get('code') for z in planned)


def test_template_labels_local_zones_not_regions():
    with open(os.path.join(PERIODIC, 'base_template.mustache'), encoding='utf-8') as f:
        tpl = f.read()
    assert 'Planned Regions' not in tpl and 'Announced Local Zones' in tpl
    html = pystache.render(tpl, {'esc_regions': {'planned': {'regions': [{'name': 'Belgium', 'code': ''}]}}})
    assert not re.search(r'<div class="region-code">\s*</div>', html)  # no empty code line


def test_lambda_role_may_read_only_the_public_region_parameters():
    with open(os.path.join(os.path.dirname(__file__), '..', 'infrastructure', 'template.yaml'), encoding='utf-8') as f:
        tpl = f.read()
    assert 'ssm:GetParametersByPath' in tpl and 'ssm:GetParameters' in tpl
    assert "parameter/aws/service/global-infrastructure/regions'" in tpl
    assert "parameter/aws/service/global-infrastructure/regions/*'" in tpl
