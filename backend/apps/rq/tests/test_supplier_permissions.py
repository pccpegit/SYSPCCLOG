"""
SYSPCC-050: who may write the supplier master.

Logistics registers a supplier while quoting («+ Nuevo» on the quotation form),
so the three logistics roles may CREATE one. Updating and deleting the shared
vendor master stays with Django admins, and every other role is read-only.
"""

import pytest
from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APIClient

from apps.core.enums import RoleChoices
from apps.core.models import UserRole
from apps.rq.models import Supplier

User = get_user_model()

URL = '/api/v1/suppliers/'
PAYLOAD = {'ruc': '20123456789', 'business_name': 'Aceros del Sur S.A.C.'}


def _client_for(user):
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def _user_with_role(role, username):
    user = User.objects.create_user(
        username=username, email=f'{username}@test.com', password='TestPass2026!',
    )
    UserRole.objects.create(user=user, role=role, is_primary=True)
    return user


@pytest.fixture
def supplier(db):
    return Supplier.objects.create(ruc='20111111111', business_name='Proveedor Existente')


@pytest.mark.django_db
class TestSupplierCreate:
    @pytest.mark.parametrize('role', [
        RoleChoices.LOGISTICS_COORDINATOR,
        RoleChoices.LOGISTICS_SUPERVISOR,
        RoleChoices.LOGISTICS_CHIEF,
    ], ids=['coordinator', 'supervisor', 'chief'])
    def test_logistics_roles_can_create(self, role):
        user = _user_with_role(role, 'logistica')
        response = _client_for(user).post(URL, PAYLOAD, format='json')
        assert response.status_code == status.HTTP_201_CREATED
        assert Supplier.objects.filter(ruc=PAYLOAD['ruc']).exists()

    def test_django_admin_can_create(self, staff_user):
        response = _client_for(staff_user).post(URL, PAYLOAD, format='json')
        assert response.status_code == status.HTTP_201_CREATED

    @pytest.mark.parametrize('role', [
        RoleChoices.REQUESTER,
        RoleChoices.PROJECT_RESIDENT,
        RoleChoices.PROJECT_CONTROL,
        RoleChoices.CENTRAL_WAREHOUSE,
        RoleChoices.SITE_WAREHOUSE,
        RoleChoices.ADMIN_MANAGER,
        RoleChoices.GENERAL_MANAGER,
    ], ids=['requester', 'resident', 'control', 'central_wh', 'site_wh', 'admin_mgr', 'gm'])
    def test_other_roles_cannot_create(self, role):
        user = _user_with_role(role, 'otro')
        response = _client_for(user).post(URL, PAYLOAD, format='json')
        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert not Supplier.objects.filter(ruc=PAYLOAD['ruc']).exists()

    def test_anonymous_cannot_create(self, db):
        response = APIClient().post(URL, PAYLOAD, format='json')
        assert response.status_code in (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN)
        assert not Supplier.objects.filter(ruc=PAYLOAD['ruc']).exists()

    @pytest.mark.parametrize('ruc', ['2012345678', '201234567890', '2012345678A', '', '２０１２３４５６７８９'],
                             ids=['short', 'long', 'letter', 'empty', 'fullwidth_digits'])
    def test_ruc_must_be_eleven_digits(self, logistics_coordinator, ruc):
        response = _client_for(logistics_coordinator).post(
            URL, {**PAYLOAD, 'ruc': ruc}, format='json',
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert 'ruc' in response.data['detail']
        assert Supplier.objects.count() == 0

    def test_duplicate_ruc_is_rejected(self, logistics_coordinator, supplier):
        response = _client_for(logistics_coordinator).post(
            URL, {**PAYLOAD, 'ruc': supplier.ruc}, format='json',
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert 'ruc' in response.data['detail']
        assert Supplier.objects.count() == 1


@pytest.mark.django_db
class TestSupplierUpdateAndDeleteStayWithAdmins:
    def test_logistics_cannot_update(self, logistics_coordinator, supplier):
        client = _client_for(logistics_coordinator)
        patch = client.patch(f'{URL}{supplier.pk}/', {'business_name': 'Otro'}, format='json')
        put = client.put(f'{URL}{supplier.pk}/', {**PAYLOAD, 'business_name': 'Otro'}, format='json')
        assert patch.status_code == status.HTTP_403_FORBIDDEN
        assert put.status_code == status.HTTP_403_FORBIDDEN
        supplier.refresh_from_db()
        assert supplier.business_name == 'Proveedor Existente'

    def test_logistics_cannot_delete(self, logistics_coordinator, supplier):
        response = _client_for(logistics_coordinator).delete(f'{URL}{supplier.pk}/')
        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert Supplier.objects.filter(pk=supplier.pk).exists()

    def test_django_admin_can_update(self, staff_user, supplier):
        response = _client_for(staff_user).patch(
            f'{URL}{supplier.pk}/', {'business_name': 'Renombrado'}, format='json',
        )
        assert response.status_code == status.HTTP_200_OK
        supplier.refresh_from_db()
        assert supplier.business_name == 'Renombrado'
