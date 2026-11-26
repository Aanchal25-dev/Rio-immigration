
from django.core.exceptions import PermissionDenied

from .models import AgencyMembership, Applicant, Services, CheckList


def get_user_agency(user):
    """
    Return the active agency for the logged-in user.
    Superusers are platform-level users and have no single agency.
    """

    if not user.is_authenticated:
        raise PermissionDenied("Authentication required.")

    if user.is_superuser:
        return None

    memberships = AgencyMembership.objects.select_related("agency").filter(
        user=user,
        is_active=True,
        agency__status="active",
    )

    # This MVP supports one agency per user.
    if memberships.count() != 1:
        raise PermissionDenied(
            "You do not have access to an active agency."
        )

    return memberships.first().agency


def get_agency_applicants(user):
    if user.is_superuser:
        return Applicant.objects.all()

    agency = get_user_agency(user)
    return Applicant.objects.filter(agency=agency)


def get_agency_services(user):
    if user.is_superuser:
        return Services.objects.all()

    agency = get_user_agency(user)
    return Services.objects.filter(agency=agency)


def get_agency_checklists(user):
    if user.is_superuser:
        return CheckList.objects.all()

    agency = get_user_agency(user)
    return CheckList.objects.filter(agency=agency)


def require_agency_owner_or_admin(user):
    """
    Allow agency owners/admins and platform superusers.
    """

    if user.is_superuser:
        return None

    agency = get_user_agency(user)

    membership = AgencyMembership.objects.get(
        user=user,
        agency=agency,
        is_active=True,
    )

    if membership.role not in ["owner", "admin"]:
        raise PermissionDenied("Agency administrator access required.")

    return agency
