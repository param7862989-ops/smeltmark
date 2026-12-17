import pytest

from core import audit
from core.models import Membership, Organisation, User
from core.tenancy import tenant


@pytest.fixture
def two_orgs():
    a, b = Organisation.objects.create(name="A Steel"), Organisation.objects.create(name="B Steel")
    ua = User.objects.create_user("a@example.com")
    ub = User.objects.create_user("b@example.com")
    Membership.objects.create(user=ua, organisation=a, role="owner")
    Membership.objects.create(user=ub, organisation=b, role="owner")
    with tenant(a.id):
        audit.record(a, ua, "test.a")
    with tenant(b.id):
        audit.record(b, ub, "test.b")
    return a, b, ua, ub


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    return tmp_path
