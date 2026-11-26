from django.contrib import admin
from import_export.admin import ExportMixin
from simple_history.admin import SimpleHistoryAdmin

from .models import (
    Applicant,
    Payments,
    Comments,
    Services,
    Profile,
    CaseWorkerAssignment,
    CheckList,
    CheckListAssignment,
    Agency,
    AgencyMembership,
)
from .tenancy import get_user_agency


# ---------------------------------------------------------------------
# Tenant mixins
# ---------------------------------------------------------------------

class AgencyScopedAdminMixin:
    """
    Super Admin sees everything. Any other staff user only sees rows of
    their own agency, and new rows are stamped with that agency.

    `agency_lookup` is the ORM path to the agency, e.g. 'agency' for models
    that own the FK, 'applicant__agency' for child tables.
    """
    agency_lookup = 'agency'

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        agency = get_user_agency(request.user)
        if agency is None:
            return qs.none()
        return qs.filter(**{self.agency_lookup: agency})

    def save_model(self, request, obj, form, change):
        if (
            not request.user.is_superuser
            and not change
            and self.agency_lookup == 'agency'
            and getattr(obj, 'agency_id', None) is None
        ):
            obj.agency = get_user_agency(request.user)
        super().save_model(request, obj, form, change)

    def get_list_filter(self, request):
        filters = list(super().get_list_filter(request))
        if request.user.is_superuser and self.agency_lookup == 'agency' and 'agency' not in filters:
            filters.append('agency')
        return filters

    def get_exclude(self, request, obj=None):
        exclude = list(super().get_exclude(request, obj) or [])
        if not request.user.is_superuser and self.agency_lookup == 'agency':
            exclude.append('agency')
        return exclude


class SuperuserOnlyAdminMixin:
    """Models that are platform-level and must never be visible to agency staff."""

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser


# ---------------------------------------------------------------------
# Tenant-owned models
# ---------------------------------------------------------------------

class ApplicantAdmin(AgencyScopedAdminMixin, ExportMixin, SimpleHistoryAdmin):
    list_display = ('client_id', 'id', 'agency', 'f_name', 'm_name', 'l_name', 'email', 'phone', 'dob',
                    'application_type', 'ready_to_submit', 'submitted', 'payment_completed', 'status')
    search_fields = ('client_id', 'f_name', 'l_name', 'email', 'phone', 'application_type', 'status',
                     'agency__name')
    list_filter = ('ready_to_submit', 'submitted', 'payment_completed', 'status')
    list_select_related = ('agency',)

    def save_model(self, request, obj, form, change):
        obj._history_user = request.user
        super().save_model(request, obj, form, change)


class ServicesAdmin(AgencyScopedAdminMixin, admin.ModelAdmin):
    list_display = ('name', 'id', 'agency', 'application_fee', 'bio_metric_fee')
    search_fields = ('name', 'agency__name')
    list_filter = ('application_fee', 'bio_metric_fee')
    list_select_related = ('agency',)


class CheckListAdmin(AgencyScopedAdminMixin, admin.ModelAdmin):
    list_display = ('name', 'id', 'agency', 'added_at', 'added_by')
    search_fields = ('name', 'agency__name')
    list_filter = ('services',)
    list_select_related = ('agency',)


# ---------------------------------------------------------------------
# Child models (tenant resolved through the applicant)
# ---------------------------------------------------------------------

class PaymentsAdmin(AgencyScopedAdminMixin, admin.ModelAdmin):
    agency_lookup = 'applicant__agency'
    list_display = ('applicant', 'id', 'added_by', 'added_at', 'amount')
    search_fields = ('applicant__client_id', 'applicant__f_name', 'applicant__l_name', 'added_by__username')
    list_filter = ('added_at',)


class CommentsAdmin(AgencyScopedAdminMixin, admin.ModelAdmin):
    agency_lookup = 'applicant__agency'
    list_display = ('applicant', 'id', 'added_by', 'added_at', 'comment')
    search_fields = ('applicant__client_id', 'applicant__f_name', 'applicant__l_name',
                     'added_by__username', 'comment')
    list_filter = ('added_at',)


class CheckListAssignmentAdmin(AgencyScopedAdminMixin, admin.ModelAdmin):
    agency_lookup = 'applicant__agency'
    list_display = ('item', 'applicant', 'id', 'assigned_by', 'added_at', 'completed')
    search_fields = ('item__name', 'applicant__client_id', 'applicant__f_name', 'applicant__l_name')


class CaseWorkerAssignmentAdmin(AgencyScopedAdminMixin, admin.ModelAdmin):
    agency_lookup = 'applicant__agency'
    list_display = ('caseworker', 'id', 'applicant', 'assigned_by', 'assigned_at')
    search_fields = ('caseworker__username', 'applicant__client_id', 'applicant__f_name', 'applicant__l_name')
    list_filter = ('caseworker',)


# ---------------------------------------------------------------------
# Platform-level models (Super Admin only)
# ---------------------------------------------------------------------

class ProfileAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = ('user', 'id', 'role', 'is_rcic')
    search_fields = ('user__username', 'user__email')
    list_filter = ('role',)


@admin.register(Agency)
class AgencyAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = ('name', 'email', 'phone', 'status', 'created_at')
    search_fields = ('name', 'email', 'phone')
    list_filter = ('status', 'created_at')


@admin.register(AgencyMembership)
class AgencyMembershipAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = ('user', 'agency', 'role', 'is_active', 'joined_at')
    search_fields = ('user__username', 'user__email', 'agency__name')
    list_filter = ('role', 'is_active', 'agency')


admin.site.register(Applicant, ApplicantAdmin)
admin.site.register(Payments, PaymentsAdmin)
admin.site.register(Comments, CommentsAdmin)
admin.site.register(Services, ServicesAdmin)
admin.site.register(Profile, ProfileAdmin)
admin.site.register(CaseWorkerAssignment, CaseWorkerAssignmentAdmin)
admin.site.register(CheckList, CheckListAdmin)
admin.site.register(CheckListAssignment, CheckListAssignmentAdmin)