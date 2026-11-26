import logging
import json
import re
from datetime import datetime, date, timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps

from django.contrib import messages
from django.contrib.auth import authenticate, login as auth_login, logout as auth_logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.db import transaction, IntegrityError
from django.db.models import Sum, Q, Prefetch, Count
from django.db.models.functions import TruncDate
from django.http import JsonResponse, HttpResponse, Http404
from django.shortcuts import redirect, get_object_or_404, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils import timezone
from django.utils.text import slugify
from django.shortcuts import render


from .models import (
    Services,
    Payments,
    Comments,
    Profile,
    CheckList,
    CheckListAssignment,
    Applicant,
    CaseWorkerAssignment,
    Agency,
    AgencyMembership,
    SubscriptionPlan,
    AgencySubscription,
)
from .tenancy import get_user_agency
from .forms import AgencyRegistrationForm
from .services import NotificationService, generate_agreement, services_checklist, ApplicantResource

logger = logging.getLogger(__name__)

ACTIVE_AGENCY_SESSION_KEY = 'active_agency_id'
MANAGER_ROLES = ('admin', 'manager')


# =====================================================================
# TENANT HELPERS
# =====================================================================

def landing_page(request):
    return render(request, 'landing.html')
    
def current_agency(request):
    """
    Agency the request is operating on.
    - Normal users: their own agency (from get_user_agency).
    - Super Admin: the agency chosen on the "select agency" screen, else None.
    """
    user = request.user
    if user.is_superuser:
        agency_id = request.session.get(ACTIVE_AGENCY_SESSION_KEY)
        return Agency.objects.filter(pk=agency_id, status='active').first() if agency_id else None
    return get_user_agency(user)


def agency_required(view):
    """
    Ensures authenticated users have an active agency and valid subscription.
    """
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        agency = current_agency(request)

        if agency is None:
            if request.user.is_superuser:
                messages.info(request, "Select an agency to continue.")
                return redirect('select_agency')
            raise PermissionDenied("No active agency membership.")

        if not request.user.is_superuser:
            if agency.status != 'active':
                raise PermissionDenied("This agency is not active.")

            subscription = AgencySubscription.objects.filter(
                agency=agency
            ).first()

            if (
                not subscription
                or subscription.status not in ('trial', 'active')
                or not subscription.current_period_end
                or subscription.current_period_end <= timezone.now()
            ):
                messages.error(
                    request,
                    "Your subscription is missing or expired. Please contact the administrator."
                )
                return redirect('agency_subscription')

        request.agency = agency
        return view(request, *args, **kwargs)

    return login_required(wrapper)

def _role(user):
    profile = getattr(user, 'profile', None)
    return getattr(profile, 'role', None)


def _is_manager(user):
    return user.is_superuser or _role(user) in MANAGER_ROLES


def agency_user_ids(agency):
    """Subquery of active user ids that belong to the agency."""
    return AgencyMembership.objects.filter(
        agency=agency,
        is_active=True,
        user__is_active=True,
    ).values('user_id')


def agency_profiles(agency, roles=None, **extra):
    qs = Profile.objects.filter(user_id__in=agency_user_ids(agency), **extra).select_related('user')
    if roles:
        qs = qs.filter(role__in=roles)
    return qs


def agency_applicants(agency):
    return Applicant.objects.filter(agency=agency)


def _safe_back(request, fallback='dashboard'):
    ref = request.META.get('HTTP_REFERER')
    if ref and url_has_allowed_host_and_scheme(
        ref, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(ref)
    return redirect(fallback)


# =====================================================================
# SUPER ADMIN: AGENCY SELECTION
# =====================================================================

@login_required
def select_agency(request):
    if not request.user.is_superuser:
        raise PermissionDenied

    if request.method == 'POST':
        agency = get_object_or_404(Agency, id=request.POST.get('agency_id'))
        request.session[ACTIVE_AGENCY_SESSION_KEY] = agency.id
        messages.success(request, f'Now working as {agency.name}.')
        return redirect('/admin-dashboard')

    agencies = Agency.objects.all().order_by('name')
    return render(request, 'admin/select_agency.html', {
        'agencies': agencies,
        'active_agency_id': request.session.get(ACTIVE_AGENCY_SESSION_KEY),
    })


@login_required
def clear_agency(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    request.session.pop(ACTIVE_AGENCY_SESSION_KEY, None)
    return redirect('superadmin_dashboard')


# =====================================================================
# AGENCY REGISTRATION / MANAGEMENT
# =====================================================================

def agency_register(request):

    if request.user.is_authenticated:
        return redirect('dashboard')

    if request.method == 'POST':

        form = AgencyRegistrationForm(request.POST)

        if form.is_valid():

            try:
                with transaction.atomic():

                    agency = Agency.objects.create(
                        name=form.cleaned_data['agency_name'],
                        email=form.cleaned_data['agency_email'],
                        phone=form.cleaned_data.get('phone'),
                        status='inactive',
                    )

                    user = User.objects.create_user(
                        username=form.cleaned_data['username'],
                        email=form.cleaned_data['owner_email'],
                        password=form.cleaned_data['password'],
                        is_active=False,
                    )

                    Profile.objects.create(
                        user=user,
                        role='admin',
                        is_rcic=False,
                    )

                    AgencyMembership.objects.create(
                        agency=agency,
                        user=user,
                        role='owner',
                        is_active=True,
                    )

                messages.success(
                    request,
                    'Agency registration submitted successfully. '
                    'Your account will be activated after approval.'
                )

                return redirect('login')

            except IntegrityError:
                messages.error(
                    request,
                    'This agency or account already exists. Please check your details.'
                )

    else:
        form = AgencyRegistrationForm()

    return render(request, 'agency_register.html', {'form': form})


@login_required


# ============================================================
# SUBSCRIPTION MANAGEMENT
# ============================================================

def _subscription_admin_denied(request):
    messages.error(request, "Super Admin access is required.")
    return redirect("dashboard")


def _subscription_plan_values(request):
    name = request.POST.get("name", "").strip()
    code = slugify(request.POST.get("code", "").strip() or name)
    description = request.POST.get("description", "").strip()
    currency = request.POST.get("currency", "CAD").strip().upper()

    if not name or not code:
        raise ValueError("Plan name and code are required.")

    if len(currency) != 3:
        raise ValueError("Currency must be a three-letter code.")

    monthly_price = Decimal(request.POST.get("monthly_price") or "0")
    yearly_price = Decimal(request.POST.get("yearly_price") or "0")
    trial_days = int(request.POST.get("trial_days") or 0)
    sort_order = int(request.POST.get("sort_order") or 0)

    if monthly_price < 0 or yearly_price < 0:
        raise ValueError("Prices cannot be negative.")

    if trial_days < 0 or sort_order < 0:
        raise ValueError("Trial days and sort order cannot be negative.")

    def optional_limit(field_name):
        raw = request.POST.get(field_name, "").strip()
        if not raw:
            return None
        value = int(raw)
        if value < 1:
            raise ValueError(f"{field_name.replace('_', ' ').title()} must be at least 1.")
        return value

    features_raw = request.POST.get("features", "{}").strip() or "{}"
    features = json.loads(features_raw)

    if not isinstance(features, dict):
        raise ValueError("Features must be a JSON object.")

    return {
        "name": name,
        "code": code,
        "description": description,
        "currency": currency,
        "monthly_price": monthly_price,
        "yearly_price": yearly_price,
        "trial_days": trial_days,
        "max_users": optional_limit("max_users"),
        "max_applicants": optional_limit("max_applicants"),
        "features": features,
        "sort_order": sort_order,
        "is_active": request.POST.get("is_active") == "on",
    }


@login_required
def manage_subscription_plans(request):
    if not request.user.is_superuser:
        return _subscription_admin_denied(request)

    plans = SubscriptionPlan.objects.all()

    return render(request, "admin/subscription_plans.html", {
        "plans": plans,
        "active_plan_count": plans.filter(is_active=True).count(),
    })


@login_required
def create_subscription_plan(request):
    if not request.user.is_superuser:
        return _subscription_admin_denied(request)

    if request.method == "POST":
        try:
            values = _subscription_plan_values(request)

            if values["is_active"] and SubscriptionPlan.objects.filter(
                is_active=True
            ).exists():
                raise ValueError(
                    "Only one active standard plan is allowed. "
                    "Edit the existing plan instead."
                )

            SubscriptionPlan.objects.create(**values)
            messages.success(request, "Subscription plan created successfully.")
            return redirect("manage_subscription_plans")

        except (ValueError, InvalidOperation, json.JSONDecodeError, IntegrityError) as exc:
            messages.error(request, f"Could not create plan: {exc}")

    return render(request, "admin/subscription_plan_form.html", {
        "plan": None,
        "features_json": "{}",
        "page_title": "Create Standard Plan",
    })


@login_required
def edit_subscription_plan(request, plan_id):
    if not request.user.is_superuser:
        return _subscription_admin_denied(request)

    plan = get_object_or_404(SubscriptionPlan, pk=plan_id)

    if request.method == "POST":
        try:
            values = _subscription_plan_values(request)

            if values["is_active"] and SubscriptionPlan.objects.filter(
                is_active=True
            ).exclude(pk=plan.pk).exists():
                raise ValueError("Another active plan already exists.")

            for field, value in values.items():
                setattr(plan, field, value)

            plan.save()
            messages.success(request, "Subscription plan updated.")
            return redirect("manage_subscription_plans")

        except (ValueError, InvalidOperation, json.JSONDecodeError, IntegrityError) as exc:
            messages.error(request, f"Could not update plan: {exc}")

    return render(request, "admin/subscription_plan_form.html", {
        "plan": plan,
        "features_json": json.dumps(plan.features, indent=2),
        "page_title": "Edit Standard Plan",
    })


@login_required
def delete_subscription_plan(request, plan_id):
    if not request.user.is_superuser:
        return _subscription_admin_denied(request)

    if request.method != "POST":
        return redirect("manage_subscription_plans")

    plan = get_object_or_404(SubscriptionPlan, pk=plan_id)
    plan.is_active = False
    plan.save(update_fields=["is_active", "updated_at"])

    messages.success(
        request,
        f"{plan.name} has been deactivated. Existing agency subscriptions are preserved."
    )
    return redirect("manage_subscription_plans")


def _subscription_period_values(status, plan, billing_cycle):
    now = timezone.now()

    if status == "trial":
        if plan.trial_days < 1:
            raise ValueError("Set trial days on the plan before assigning a trial.")

        end = now + timedelta(days=plan.trial_days)
        return {
            "trial_started_at": now,
            "trial_ends_at": end,
            "current_period_start": now,
            "current_period_end": end,
        }

    if status == "active":
        duration = timedelta(days=30 if billing_cycle == "monthly" else 365)
        return {
            "trial_started_at": None,
            "trial_ends_at": None,
            "current_period_start": now,
            "current_period_end": now + duration,
        }

    if status in ("expired", "cancelled"):
        return {
            "current_period_end": now,
            "cancel_at_period_end": False,
        }

    return {}


def _refresh_subscription_expiry(subscription):
    now = timezone.now()
    if (
        subscription.status in ("trial", "active")
        and subscription.current_period_end
        and subscription.current_period_end <= now
    ):
        subscription.status = "expired"
        subscription.save(update_fields=["status", "updated_at"])


@login_required
def manage_agency_subscriptions(request):
    if not request.user.is_superuser:
        return _subscription_admin_denied(request)

    subscriptions = AgencySubscription.objects.select_related(
        "agency", "plan", "assigned_by"
    ).prefetch_related("agency__memberships__user")

    for subscription in subscriptions:
        _refresh_subscription_expiry(subscription)

    agencies_without_subscription = Agency.objects.filter(
        subscription__isnull=True
    ).prefetch_related("memberships__user").order_by("name")

    return render(request, "admin/agency_subscriptions.html", {
        "subscriptions": subscriptions,
        "agencies_without_subscription": agencies_without_subscription,
        "total_subscriptions": AgencySubscription.objects.count(),
        "trial_count": AgencySubscription.objects.filter(status="trial").count(),
        "active_count": AgencySubscription.objects.filter(status="active").count(),
        "expired_count": AgencySubscription.objects.filter(status="expired").count(),
    })


@login_required
def assign_agency_subscription(request):
    if not request.user.is_superuser:
        return _subscription_admin_denied(request)

    agencies = Agency.objects.filter(
        subscription__isnull=True
    ).order_by("name")
    plans = SubscriptionPlan.objects.filter(is_active=True).order_by("sort_order")

    if request.method == "POST":
        try:
            agency = get_object_or_404(
                Agency, pk=request.POST.get("agency")
            )
            plan = get_object_or_404(
                SubscriptionPlan,
                pk=request.POST.get("plan"),
                is_active=True
            )

            if AgencySubscription.objects.filter(agency=agency).exists():
                raise ValueError("This agency already has a subscription. Edit it instead.")

            status = request.POST.get("status", "trial")
            billing_cycle = request.POST.get("billing_cycle", "monthly")

            if status not in ("trial", "active"):
                raise ValueError("New subscriptions must start as Trial or Active.")

            if billing_cycle not in ("monthly", "yearly"):
                raise ValueError("Invalid billing cycle.")

            dates = _subscription_period_values(status, plan, billing_cycle)

            AgencySubscription.objects.create(
                agency=agency,
                plan=plan,
                status=status,
                billing_cycle=billing_cycle,
                assigned_by=request.user,
                **dates
            )

            messages.success(
                request,
                f"{plan.name} subscription assigned to {agency.name}."
            )
            return redirect("manage_agency_subscriptions")

        except (ValueError, IntegrityError) as exc:
            messages.error(request, f"Could not assign subscription: {exc}")

    selected_agency = request.GET.get("agency", "")

    return render(request, "admin/agency_subscription_form.html", {
        "page_title": "Assign Agency Subscription",
        "agencies": agencies,
        "plans": plans,
        "selected_agency": selected_agency,
        "subscription": None,
    })


@login_required
def view_agency_subscription(request, agency_id):
    if not request.user.is_superuser:
        return _subscription_admin_denied(request)

    agency = get_object_or_404(Agency, pk=agency_id)
    subscription = get_object_or_404(
        AgencySubscription.objects.select_related("agency", "plan", "assigned_by"),
        agency=agency
    )
    _refresh_subscription_expiry(subscription)

    return render(request, "admin/agency_subscription_detail.html", {
        "agency": agency,
        "subscription": subscription,
        "is_superadmin": True,
    })


@login_required
def edit_agency_subscription(request, subscription_id):
    if not request.user.is_superuser:
        return _subscription_admin_denied(request)

    subscription = get_object_or_404(
        AgencySubscription.objects.select_related("agency", "plan"),
        pk=subscription_id
    )
    plans = SubscriptionPlan.objects.filter(
        Q(is_active=True) | Q(pk=subscription.plan_id)
    ).order_by("sort_order")

    if request.method == "POST":
        try:
            plan = get_object_or_404(
                plans, pk=request.POST.get("plan")
            )
            status = request.POST.get("status")
            billing_cycle = request.POST.get("billing_cycle")

            valid_statuses = {value for value, label in AgencySubscription.STATUS_CHOICES}
            if status not in valid_statuses:
                raise ValueError("Invalid subscription status.")

            if billing_cycle not in ("monthly", "yearly"):
                raise ValueError("Invalid billing cycle.")

            changed_period = (
                plan.pk != subscription.plan_id
                or status != subscription.status
                or billing_cycle != subscription.billing_cycle
            )

            subscription.plan = plan
            subscription.status = status
            subscription.billing_cycle = billing_cycle

            if changed_period:
                dates = _subscription_period_values(status, plan, billing_cycle)
                for field, value in dates.items():
                    setattr(subscription, field, value)

            subscription.assigned_by = request.user
            subscription.save()

            messages.success(request, "Agency subscription updated.")
            return redirect(
                "view_agency_subscription",
                agency_id=subscription.agency_id
            )

        except (ValueError, IntegrityError) as exc:
            messages.error(request, f"Could not update subscription: {exc}")

    return render(request, "admin/agency_subscription_form.html", {
        "page_title": "Edit Agency Subscription",
        "agencies": [subscription.agency],
        "plans": plans,
        "selected_agency": subscription.agency_id,
        "subscription": subscription,
    })


@login_required
def delete_agency_subscription(request, subscription_id):
    if not request.user.is_superuser:
        return _subscription_admin_denied(request)

    if request.method != "POST":
        return redirect("manage_agency_subscriptions")

    subscription = get_object_or_404(
        AgencySubscription.objects.select_related("agency"),
        pk=subscription_id
    )
    agency_id = subscription.agency_id
    subscription.status = "cancelled"
    subscription.cancel_at_period_end = False
    subscription.current_period_end = timezone.now()
    subscription.save(update_fields=[
        "status", "cancel_at_period_end", "current_period_end", "updated_at"
    ])

    messages.success(
        request,
        "Subscription cancelled. Its record has been retained."
    )
    return redirect("view_agency_subscription", agency_id=agency_id)


@login_required
def agency_subscription(request):
    if request.user.is_superuser:
        return redirect("manage_agency_subscriptions")

    agency = get_user_agency(request.user)
    membership = get_object_or_404(
        AgencyMembership,
        agency=agency,
        user=request.user,
        is_active=True
    )

    if membership.role not in ("owner", "admin"):
        raise PermissionDenied("Agency owner or administrator access required.")

    subscription = AgencySubscription.objects.filter(
        agency=agency
    ).select_related("plan").first()

    if subscription:
        _refresh_subscription_expiry(subscription)

    return render(request, "agency_subscription.html", {
        "agency": agency,
        "subscription": subscription,
    })



def manage_agencies(request):

    if not request.user.is_superuser:
        messages.error(request, "You are not authorized to access this page.")
        return redirect('dashboard')

    agencies = Agency.objects.prefetch_related(
        Prefetch(
            'memberships',
            queryset=AgencyMembership.objects.filter(
                role='owner'
            ).select_related('user'),
            to_attr='owner_memberships'
        )
    ).order_by('-created_at')

    context = {
        'agencies': agencies,
        'pending_count': Agency.objects.filter(status='inactive').count(),
        'active_count': Agency.objects.filter(status='active').count(),
        'suspended_count': Agency.objects.filter(status='suspended').count(),
    }

    return render(request, 'admin/manage_agencies.html', context)

@login_required
def agency_detail(request, agency_id):

    if not request.user.is_superuser:
        messages.error(request, "Super Admin access is required.")
        return redirect("dashboard")

    agency = get_object_or_404(Agency, pk=agency_id)

    # Agency members and owner
    memberships = AgencyMembership.objects.filter(
        agency=agency
    ).select_related("user").order_by("role", "user__username")

    owner = memberships.filter(role="owner").first()

    # Agency-specific operational records
    applicants = Applicant.objects.filter(agency=agency)
    services = Services.objects.filter(agency=agency)
    checklists = CheckList.objects.filter(agency=agency)

    # Agency-specific accounting records
    from accounting.models import (
        Account,
        Expense,
        Invoice,
        Payment as AccountingPayment,
        Transaction,
    )

    invoices = Invoice.objects.filter(agency=agency)
    payments = AccountingPayment.objects.filter(agency=agency)

    expenses = Expense.objects.filter(agency=agency)
    transactions = Transaction.objects.filter(agency=agency)
    accounts = Account.objects.filter(agency=agency)

    # Current agency subscription
    subscription = AgencySubscription.objects.filter(
        agency=agency
    ).select_related("plan").first()

    if subscription:
        _refresh_subscription_expiry(subscription)

    context = {
        "agency": agency,
        "owner": owner,
        "memberships": memberships,

        "total_members": memberships.count(),
        "active_members": memberships.filter(is_active=True).count(),

        "total_applicants": applicants.count(),
        "recent_applicants": applicants.order_by("-id")[:8],

        "total_services": services.count(),
        "total_checklists": checklists.count(),

        "total_invoices": invoices.count(),
        "recent_invoices": invoices.select_related(
            "applicant"
        ).order_by("-created_at")[:5],

        "total_payments": payments.count(),
        "total_expenses": expenses.count(),
        "total_transactions": transactions.count(),
        "total_accounts": accounts.count(),

        "subscription": subscription,
    }

    return render(
        request,
        "admin/agency_detail.html",
        context
    )

@login_required
def update_agency_status(request, agency_id):
    if not request.user.is_superuser:
        messages.error(request, "You are not authorized to perform this action.")
        return redirect('dashboard')

    if request.method != 'POST':
        return redirect('manage_agencies')

    agency = get_object_or_404(Agency, id=agency_id)
    new_status = request.POST.get('status')

    if new_status not in ['active', 'inactive', 'suspended']:
        messages.error(request, "Invalid agency status.")
        return redirect('manage_agencies')

    agency.status = new_status
    agency.save(update_fields=['status'])

    # Owners are (de)activated with the agency. All other employees are
    # blocked at request time by @agency_required while status != 'active'.
    memberships = AgencyMembership.objects.filter(
        agency=agency,
        role='owner'
    ).select_related('user')

    for membership in memberships:
        membership.user.is_active = (new_status == 'active')
        membership.user.save(update_fields=['is_active'])

    messages.success(request, f'{agency.name} status updated to {new_status}.')

    return redirect('manage_agencies')


@login_required
def superadmin_dashboard(request):

    if not request.user.is_superuser:
        messages.error(request, "You are not authorized to access this page.")
        return redirect('dashboard')

    recent_agencies = Agency.objects.prefetch_related(
        Prefetch(
            'memberships',
            queryset=AgencyMembership.objects.filter(
                role='owner'
            ).select_related('user'),
            to_attr='owner_memberships'
        )
    ).select_related(
        'subscription__plan'
    ).order_by('-created_at')[:10]

    context = {
        'total_agencies': Agency.objects.count(),
        'pending_agencies': Agency.objects.filter(status='inactive').count(),
        'active_agencies': Agency.objects.filter(status='active').count(),
        'suspended_agencies': Agency.objects.filter(status='suspended').count(),
        'active_agency': current_agency(request),
        'recent_agencies': recent_agencies,
    }

    return render(request, 'admin/superadmin_dashboard.html', context)
# =====================================================================
# AUTH
# =====================================================================

@login_required
def platform_users(request):
    if not request.user.is_superuser:
        raise PermissionDenied("Super Admin access required.")

    users = User.objects.prefetch_related(
        Prefetch(
            'agency_memberships',
            queryset=AgencyMembership.objects.select_related('agency').order_by('agency__name'),
            to_attr='platform_memberships'
        )
    ).order_by('-date_joined')

    platform_users = []

    for user in users:
        profile = getattr(user, 'profile', None)
        memberships = user.platform_memberships

        # Show users without an agency membership too, including platform admins.
        if not memberships:
            platform_users.append({
                'user': user,
                'agency': None,
                'membership_role': None,
                'membership_active': None,
                'profile_role': profile.get_role_display() if profile else 'No role',
            })
            continue

        for membership in memberships:
            platform_users.append({
                'user': user,
                'agency': membership.agency,
                'membership_role': membership.get_role_display(),
                'membership_active': membership.is_active,
                'profile_role': profile.get_role_display() if profile else 'No role',
            })

    return render(request, 'admin/platform_users.html', {
        'platform_users': platform_users,
        'total_users': User.objects.count(),
        'active_users': User.objects.filter(is_active=True).count(),
        'inactive_users': User.objects.filter(is_active=False).count(),
    })


@login_required
def all_applicants(request):
    if not request.user.is_superuser:
        raise PermissionDenied("Super Admin access required.")

    applicants = Applicant.objects.select_related(
        'agency', 'added_by'
    ).order_by('-added_at')

    return render(request, 'admin/all_applicants.html', {
        'applicants': applicants,
        'total_applicants': applicants.count(),
        'assigned_applicants': applicants.filter(agency__isnull=False).count(),
        'unassigned_applicants': applicants.filter(agency__isnull=True).count(),
    })


@login_required
def platform_reports(request):
    if not request.user.is_superuser:
        raise PermissionDenied("Super Admin access required.")

    agencies = Agency.objects.annotate(
        total_users=Count('memberships', filter=Q(memberships__is_active=True), distinct=True),
        total_applicants=Count('applicants', distinct=True),
    ).order_by('name')

    context = {
        'total_agencies': Agency.objects.count(),
        'active_agencies': Agency.objects.filter(status='active').count(),
        'pending_agencies': Agency.objects.filter(status='inactive').count(),
        'suspended_agencies': Agency.objects.filter(status='suspended').count(),

        'total_users': User.objects.count(),
        'active_users': User.objects.filter(is_active=True).count(),
        'inactive_users': User.objects.filter(is_active=False).count(),

        'total_applicants': Applicant.objects.count(),
        'assigned_applicants': Applicant.objects.filter(agency__isnull=False).count(),
        'unassigned_applicants': Applicant.objects.filter(agency__isnull=True).count(),

        'agencies': agencies,
    }

    return render(request, 'admin/platform_reports.html', context)


@login_required
def platform_edit_user(request, user_id):
    if not request.user.is_superuser:
        raise PermissionDenied("Super Admin access required.")

    platform_user = get_object_or_404(User, id=user_id)

    if request.method == "POST":
        username = request.POST.get("username", "").strip()

        if not username:
            messages.error(request, "Username is required.")
        elif User.objects.exclude(id=platform_user.id).filter(username=username).exists():
            messages.error(request, "Username already exists.")
        else:
            platform_user.username = username
            platform_user.first_name = request.POST.get("first_name", "").strip()
            platform_user.last_name = request.POST.get("last_name", "").strip()
            platform_user.email = request.POST.get("email", "").strip()
            platform_user.is_active = request.POST.get("is_active") == "1"
            platform_user.save()

            profile = getattr(platform_user, 'profile', None)
            if profile:
                role = request.POST.get("role")
                valid_roles = dict(Profile.ROLE_CHOICES)
                if role in valid_roles:
                    profile.role = role
                    profile.save()

            messages.success(request, "User updated successfully.")
            return redirect("platform_users")

    return render(request, "admin/platform_edit_user.html", {
        "platform_user": platform_user,
        "profile": getattr(platform_user, 'profile', None),
    })


@login_required
def platform_delete_user(request, user_id):
    if not request.user.is_superuser:
        raise PermissionDenied("Super Admin access required.")

    if request.method != "POST":
        raise PermissionDenied("POST request required.")

    platform_user = get_object_or_404(User, id=user_id)

    if platform_user.id == request.user.id or platform_user.is_superuser:
        messages.error(request, "You cannot delete a Super Admin account.")
    elif platform_user.applicant.exists() or platform_user.rcic.exists():
        messages.error(
            request,
            "This user is linked to applicant records. Deactivate the account instead."
        )
    else:
        platform_user.delete()
        messages.success(request, "User deleted successfully.")

    return redirect("platform_users")


@login_required
def platform_edit_applicant(request, applicant_id):
    if not request.user.is_superuser:
        raise PermissionDenied("Super Admin access required.")

    applicant = get_object_or_404(Applicant, id=applicant_id)

    if request.method == "POST":
        client_id = request.POST.get("client_id", "").strip()
        agency_id = request.POST.get("agency") or None

        if not client_id:
            messages.error(request, "Client ID is required.")
        else:
            applicant.client_id = client_id
            applicant.f_name = request.POST.get("f_name", "").strip()
            applicant.m_name = request.POST.get("m_name", "").strip()
            applicant.l_name = request.POST.get("l_name", "").strip()
            applicant.email = request.POST.get("email", "").strip() or None
            applicant.phone = request.POST.get("phone") or None
            applicant.address = request.POST.get("address", "").strip()
            applicant.application_type = request.POST.get("application_type", "").strip()
            applicant.status = request.POST.get("status", "").strip()

            applicant.agency = (
                get_object_or_404(Agency, id=agency_id)
                if agency_id else None
            )

            applicant.save()
            messages.success(request, "Applicant updated successfully.")
            return redirect("all_applicants")

    return render(request, "admin/platform_edit_applicant.html", {
        "applicant": applicant,
        "agencies": Agency.objects.order_by("name"),
    })


@login_required
def platform_delete_applicant(request, applicant_id):
    if not request.user.is_superuser:
        raise PermissionDenied("Super Admin access required.")

    if request.method != "POST":
        raise PermissionDenied("POST request required.")

    applicant = get_object_or_404(Applicant, id=applicant_id)
    applicant.delete()

    messages.success(request, "Applicant deleted successfully.")
    return redirect("all_applicants")


def welcome(request):
    if request.user.is_authenticated:
        return redirect('dashboard')
    return render(request, 'login.html')


def login(request):

    if request.user.is_authenticated:
        return redirect('dashboard')

    if request.method == 'POST':

        email_or_username = request.POST.get('email', '').strip()
        password = request.POST.get('password')

        user_obj = User.objects.filter(username__iexact=email_or_username).first()

        if not user_obj:
            user_obj = User.objects.filter(email__iexact=email_or_username).first()

        if user_obj:
            user = authenticate(request, username=user_obj.username, password=password)
        else:
            user = None

        if user is not None:
            auth_login(request, user)
            return redirect('dashboard')

        messages.error(
            request,
            'Invalid email/username or password. Your account may also be awaiting approval.'
        )
        return redirect('login')

    return render(request, 'login.html')


@login_required
def logout(request):
    auth_logout(request)
    return redirect('/')


# =====================================================================
# SERVICES & CHECKLISTS
# =====================================================================

@agency_required
def services(request):
    agency = request.agency

    if request.method == 'POST':
        service_name = request.POST.get('service_name', '').strip()
        application_fee = request.POST.get('application_fee')
        biometric_fee = request.POST.get('biometric_fee')
        selected_checklists = request.POST.getlist('checklists')

        if not service_name:
            messages.error(request, "Service name is required.")
            return redirect('/services')

        # Every selected checklist must belong to this agency.
        checklist_items = CheckList.objects.filter(
            agency=agency,
            id__in=selected_checklists
        )

        if checklist_items.count() != len(set(selected_checklists)):
            messages.error(request, "Invalid checklist selection.")
            return redirect('/services')

        service_id = request.POST.get('service_id')

        if service_id:
            service = get_object_or_404(Services.objects.filter(agency=agency), id=service_id)
            service.name = service_name
            service.application_fee = application_fee
            service.bio_metric_fee = biometric_fee
            service.save()
            messages.success(request, 'Service Updated Successfully')
        else:
            service = Services.objects.create(
                agency=agency,
                name=service_name,
                application_fee=application_fee,
                bio_metric_fee=biometric_fee
            )
            messages.success(request, 'Service Added Successfully')

        service.checklist_items.set(checklist_items)

        checklists = CheckList.objects.filter(
            agency=agency,
            services=service,
            is_active=True
        )

        service.check_list = services_checklist(checklists, service.name)
        service.save()

        return redirect('/services')

    return render(request, 'services.html', {
        'services': Services.objects.filter(agency=agency, is_active=True),
        'checklists': CheckList.objects.filter(agency=agency, is_active=True),
    })


@agency_required
def get_service_checklist(request):
    agency = request.agency

    service = get_object_or_404(
        Services.objects.filter(agency=agency),
        id=request.GET.get('service_id')
    )

    assigned_checklists = CheckList.objects.filter(
        agency=agency,
        services=service
    ).values_list('id', flat=True)

    return JsonResponse({'assigned_checklists': list(assigned_checklists)})


@agency_required
def check_list(request):
    agency = request.agency

    if request.method == 'POST':
        check_list_name = request.POST.get('check_list_name', '').strip()

        if not check_list_name:
            messages.error(request, "Checklist name is required.")
            return redirect('/check-list')

        CheckList.objects.create(
            agency=agency,
            name=check_list_name,
            added_by=request.user
        )

        messages.success(request, "Checklist added successfully.")
        return redirect('/check-list')

    return render(request, 'check_list.html', {
        'check_list': CheckList.objects.filter(agency=agency, is_active=True)
    })


@agency_required
def deactivate_service(request):
    if request.method != 'POST':
        return redirect('/services')

    service = get_object_or_404(
        Services.objects.filter(agency=request.agency),
        id=request.POST.get('service_id')
    )

    service.is_active = False
    service.save(update_fields=['is_active'])

    messages.success(request, 'Service Deactivated Successfully')
    return redirect('/services')


# =====================================================================
# APPLICATION LISTS
# =====================================================================

def _application_assignments_for_user(user, applicants):
    """
    Assignments visible to the current user, from an already
    agency-scoped applicant queryset.
    """
    if _is_manager(user):
        return applicants.prefetch_related('assignments', 'assignments__caseworker')

    return CaseWorkerAssignment.objects.filter(
        applicant__in=applicants,
        caseworker=user
    ).select_related('applicant', 'caseworker')


def _application_list(request, applicants, title):
    return render(request, 'applications.html', {
        "type": title,
        "caseworker_assignments": _application_assignments_for_user(request.user, applicants),
        "is_staff": _is_manager(request.user),
    })



@agency_required
def search_applications(request):
    agency = request.agency

    applicants = agency_applicants(agency)

    filter_dict = {}
    search_client_id = request.GET.get('search_client_id')
    search_phone = request.GET.get('search_phone')
    search_email = request.GET.get('search_email')
    search_application_status = request.GET.get('search_application_status')
    search_start_date = request.GET.get('search_start_date')
    search_end_date = request.GET.get('search_end_date')
    search_payment_status = request.GET.get('search_payment_status')
    search_uci_number = request.GET.get('search_uci_number')

    if search_client_id:
        filter_dict['client_id__icontains'] = search_client_id

    if search_uci_number:
        filter_dict['uci_number__icontains'] = search_uci_number

    if search_phone:
        filter_dict['phone__icontains'] = search_phone

    if search_email:
        filter_dict['email__icontains'] = search_email

    if search_application_status == 'pending':
        filter_dict.update(
            ready_to_submit=False,
            submitted=False,
            is_approved=False,
            is_rejected=False,
            is_backedout=False
        )
    elif search_application_status == 'ready':
        filter_dict.update(
            ready_to_submit=True,
            submitted=False,
            is_backedout=False
        )
    elif search_application_status == 'submitted':
        filter_dict.update(submitted=True, is_backedout=False)
    elif search_application_status == 'approved':
        filter_dict.update(is_approved=True, is_backedout=False)
    elif search_application_status == 'rejected':
        filter_dict.update(is_rejected=True, is_backedout=False)
    elif search_application_status == 'backedout':
        filter_dict['is_backedout'] = True
    elif not search_application_status:
        filter_dict['is_backedout'] = False

    try:
        if search_start_date:
            filter_dict['added_at__gte'] = datetime.strptime(
                search_start_date + " 00:00:00",
                "%Y-%m-%d %H:%M:%S"
            )

        if search_end_date:
            filter_dict['added_at__lte'] = datetime.strptime(
                search_end_date + " 23:59:59",
                "%Y-%m-%d %H:%M:%S"
            )
    except ValueError:
        messages.error(request, "Invalid date filter.")
        return redirect('search_applications')

    if search_payment_status == 'pending':
        filter_dict['payment_completed'] = False
        filter_dict['is_backedout'] = False
    elif search_payment_status == 'full_paid':
        filter_dict['payment_completed'] = True
        filter_dict['is_backedout'] = False

    if filter_dict:
        applicants = applicants.filter(**filter_dict)

    if _role(request.user) == 'caseworker':
        assigned_ids = CaseWorkerAssignment.objects.filter(
            applicant__agency=agency,
            caseworker=request.user
        ).values_list('applicant_id', flat=True)

        applicants = applicants.filter(id__in=assigned_ids)

    return render(request, 'search_applications.html', {
        'applicants': applicants,
        'today': date.today().isoformat(),
    })


@agency_required
def rejected_applications(request):
    applicants = agency_applicants(request.agency).filter(is_rejected=True)
    return _application_list(request, applicants, "Rejected Applications")


@agency_required
def accepted_applications(request):
    applicants = agency_applicants(request.agency).filter(is_approved=True)
    return _application_list(request, applicants, "Accepted Applications")


@agency_required
def completed_applications(request):
    applicants = agency_applicants(request.agency).filter(submitted=True, payment_completed=True)
    return _application_list(request, applicants, "Completed Applications")


@agency_required
def submitted_applications(request):
    applicants = agency_applicants(request.agency).filter(
        submitted=True, is_approved=False, is_rejected=False)
    return _application_list(request, applicants, "Submitted Applications")


@agency_required
def pending_applications(request):
    applicants = agency_applicants(request.agency).filter(submitted=False, is_backedout=False)
    return _application_list(request, applicants, "Pending Applications")


@agency_required
def ready_for_review(request):
    applicants = agency_applicants(request.agency).filter(
        ready_to_review=True, ready_to_submit=False, submitted=False)
    return _application_list(request, applicants, "Ready for Review Applications")


@agency_required
def unassigned_applications(request):
    agency = request.agency
    return render(request, 'unassigned_applications.html', {
        "type": "Unassigned Applications",
        "unassigned_applicants": agency_applicants(agency).filter(assignments__isnull=True),
        "caseworkers": agency_profiles(agency, ['caseworker', 'manager', 'admin']),
    })


@agency_required
def my_applications(request):
    assigned_applicants = CaseWorkerAssignment.objects.filter(
        caseworker=request.user,
        applicant__agency=request.agency,
    ).select_related('applicant', 'caseworker')

    return render(request, 'my_applications.html', {
        'assigned_applicants': assigned_applicants
    })


@agency_required
def assign_caseworker(request):
    if request.method != 'POST':
        return redirect('unassigned_applications')

    agency = request.agency

    # Assignment permission: agency owner/admin, or an application manager.
    if not request.user.is_superuser:
        actor_membership = AgencyMembership.objects.filter(
            user=request.user,
            agency=agency,
            is_active=True,
            agency__status='active',
        ).first()

        if not actor_membership or (
            actor_membership.role not in ['owner', 'admin']
            and _role(request.user) != 'manager'
        ):
            raise PermissionDenied("You are not allowed to assign caseworkers.")

    applicant = get_object_or_404(
        agency_applicants(agency).select_related('rcic'),
        id=request.POST.get('applicant_id')
    )

    # The selected employee must belong to the same agency.
    membership = get_object_or_404(
        AgencyMembership.objects.select_related('user'),
        agency=agency,
        user_id=request.POST.get('caseworker_id'),
        is_active=True,
        user__is_active=True
    )

    caseworker = membership.user

    if not hasattr(caseworker, 'profile'):
        messages.error(request, "Selected employee has no profile.")
        return redirect('unassigned_applications')

    if caseworker.profile.role not in ['caseworker', 'manager', 'admin']:
        messages.error(request, "Selected user cannot be assigned as a caseworker.")
        return redirect('unassigned_applications')

    CaseWorkerAssignment.objects.get_or_create(
        applicant=applicant,
        caseworker=caseworker,
        defaults={'assigned_by': request.user}
    )

    recipients_email = set()

    if caseworker.email:
        recipients_email.add(caseworker.email)

    if applicant.rcic and applicant.rcic.email:
        recipients_email.add(applicant.rcic.email)

    recipients_email.update(
        User.objects.filter(
            id__in=agency_user_ids(agency),
            profile__role__in=['manager', 'admin'],
        ).exclude(email='').values_list('email', flat=True)
    )

    recipients_email.discard(request.user.email)

    email_body = f"""
    This is to inform you that the caseworker {caseworker} has been
    assigned for the following applicant:

    <br><br>
    <b>Client ID</b>: {applicant.client_id}<br>
    <b>Applicant Name</b>: {applicant.f_name} {applicant.m_name} {applicant.l_name}<br>
    <b>Email</b>: {applicant.email}<br>
    <b>Phone</b>: {applicant.phone}<br>
    <b>Date of Birth</b>: {applicant.dob}<br>
    <b>Address</b>: {applicant.address}<br>
    <br><br>
    Please log in to the system to view the applicant's details.
    """

    if recipients_email:
        NotificationService.send_email_notification(
            f"Applicant {applicant.client_id} Assigned to {caseworker}",
            email_body,
            list(recipients_email)
        )

    messages.success(
        request,
        f'Caseworker {caseworker.username} has been assigned to {applicant}.'
    )

    return redirect('unassigned_applications')


# =====================================================================
# SETTINGS & USERS
# =====================================================================

@login_required
def settings(request):
    form = PasswordChangeForm(request.user)
    return render(request, 'settings.html', {'form': form})


@login_required
def users(request):
    # Super Admin manages agencies separately, not through this page.
    if request.user.is_superuser:
        return redirect('superadmin_dashboard')

    agency = get_user_agency(request.user)

    if agency is None:
        raise PermissionDenied("Agency context required.")

    actor_membership = get_object_or_404(
        AgencyMembership,
        user=request.user,
        agency=agency,
        is_active=True
    )

    if actor_membership.role not in ['owner', 'admin']:
        raise PermissionDenied("You are not allowed to manage employees.")

    if request.method == 'POST':
        user_id = request.POST.get('user_id')
        user_name = request.POST.get('user_name', '').strip()
        user_email = request.POST.get('user_email', '').strip().lower()
        user_role = request.POST.get('user_role')
        user_password = request.POST.get('user_password')
        is_rcic = request.POST.get('is_rcic') == 'yes'

        if not user_name or not user_email or not user_role:
            messages.error(request, "Name, email and role are required.")
            return redirect('users')

        allowed_roles = {choice[0] for choice in Profile.ROLE_CHOICES}

        if user_role not in allowed_roles:
            messages.error(request, "Invalid employee role.")
            return redirect('users')

        first_name, *last_name_parts = user_name.split()
        last_name = ' '.join(last_name_parts)

        try:
            with transaction.atomic():

                if user_id:
                    membership = get_object_or_404(
                        AgencyMembership.objects.select_related('user'),
                        user_id=user_id,
                        agency=agency,
                        is_active=True
                    )

                    user = membership.user

                    if user.is_superuser:
                        raise PermissionDenied("Super Admin accounts cannot be edited here.")

                    if User.objects.filter(email__iexact=user_email).exclude(id=user.id).exists():
                        messages.error(request, "This email is already being used.")
                        return redirect('users')

                    user.first_name = first_name
                    user.last_name = last_name
                    user.email = user_email

                    if user_password:
                        user.set_password(user_password)

                    user.save()

                    profile, created = Profile.objects.get_or_create(
                        user=user,
                        defaults={'role': user_role, 'is_rcic': is_rcic}
                    )
                    profile.role = user_role
                    profile.is_rcic = is_rcic
                    profile.save()

                    messages.success(request, "User updated successfully.")

                else:
                    if User.objects.filter(username__iexact=user_email).exists():
                        messages.error(request, "An account with this email already exists.")
                        return redirect('users')

                    if not user_password:
                        messages.error(request, "Password is required for a new employee.")
                        return redirect('users')

                    user = User.objects.create_user(
                        username=user_email,
                        email=user_email,
                        password=user_password,
                        first_name=first_name,
                        last_name=last_name,
                        is_active=True
                    )

                    Profile.objects.create(user=user, role=user_role, is_rcic=is_rcic)

                    AgencyMembership.objects.update_or_create(
                        user=user,
                        agency=agency,
                        defaults={'role': 'employee', 'is_active': True}
                    )

                    messages.success(request, "User added successfully.")

            return redirect('users')

        except IntegrityError:
            messages.error(request, "Could not save this user because the account already exists.")
            return redirect('users')

    agency_users = User.objects.filter(
        id__in=agency_user_ids(agency),
        is_staff=False,
        is_superuser=False
    ).select_related('profile').order_by('first_name', 'username')

    return render(request, 'users.html', {
        'roles': Profile.ROLE_CHOICES,
        'users': agency_users,
    })


# =====================================================================
# AJAX DUPLICATE CHECKS (agency-scoped: never reveal other agencies' clients)
# =====================================================================

@agency_required
def check_email(request):
    email = request.GET.get('email')
    matches = agency_applicants(request.agency).filter(email=email)
    if email and matches.exists():
        return JsonResponse({'exists': True, 'client_id': [i.client_id for i in matches]})
    return JsonResponse({'exists': False})


@agency_required
def check_phone(request):
    phone = request.GET.get('phone')
    matches = agency_applicants(request.agency).filter(phone=phone)
    if phone and matches.exists():
        return JsonResponse({'exists': True, 'client_id': [i.client_id for i in matches]})
    return JsonResponse({'exists': False})


# =====================================================================
# APPLICANTS
# =====================================================================

@agency_required
def add_applicant(request):
    agency = request.agency

    if request.method == 'POST':

        try:
            # Imported lazily (as before) to avoid circular imports.
            from accounting.models import (
                Invoice as AccountingInvoice,
                InvoiceItem as AccountingInvoiceItem,
                TaxSlab,
                BusinessInfo,
            )

            f_name = request.POST.get('f_name')
            m_name = request.POST.get('m_name')
            l_name = request.POST.get('l_name')
            email = request.POST.get('email')
            phone = request.POST.get('phone')
            address = request.POST.get('address')
            dob = request.POST.get('dob')

            try:
                if not dob or len(dob) != 10 or dob[4] != '-' or dob[7] != '-':
                    raise ValueError
                date.fromisoformat(dob)
            except ValueError:
                messages.error(request, 'Enter a valid date of birth with a four-digit year.')
                return redirect('add_applicant')

            application_fee_amount = float(request.POST.get('application_fee', 0))
            biometric_fee_amount = float(request.POST.get('biometric_fee', 0))
            client_retained_amount = float(request.POST.get('amount_retained', 0))
            tax_amount = float(request.POST.get('taxes', 0))
            total_fee_amount = float(request.POST.get('total_fee', 0))
            balance_amount = float(request.POST.get('balance', 0))
            advance_amount = float(request.POST.get('advance', 0))

            r_f_name = request.POST.get('r_f_name')
            r_m_name = request.POST.get('r_m_name')
            r_l_name = request.POST.get('r_l_name')

            with transaction.atomic():

                # Service and RCIC must belong to the current agency.
                application_type = get_object_or_404(
                    Services,
                    id=request.POST.get('application_type'),
                    agency=agency,
                    is_active=True,
                )

                rcic = get_object_or_404(
                    agency_profiles(agency, is_rcic=True),
                    user__id=request.POST.get('rcic'),
                ).user

                client_id = f'R{int(datetime.timestamp(datetime.now()))}'

                new_applicant = Applicant.objects.create(
                    agency=agency,
                    address=address,
                    added_by=request.user,
                    client_id=client_id,
                    f_name=f_name,
                    m_name=m_name,
                    l_name=l_name,
                    email=email,
                    phone=phone,
                    dob=dob,
                    application_type=application_type.name,
                    application_fee_amount=application_fee_amount,
                    biometric_fee_amount=biometric_fee_amount,
                    client_retained_amount=client_retained_amount,
                    tax_amount=tax_amount,
                    total_fee_amount=total_fee_amount,
                    balance_amount=balance_amount,
                    advance_amount=advance_amount,
                    status="Pending",
                    r_f_name=r_f_name,
                    r_m_name=r_m_name,
                    r_l_name=r_l_name,
                    rcic=rcic
                )

                new_applicant.service_agreement = generate_agreement(new_applicant)
                new_applicant.save()

                if advance_amount > 0:
                    Payments.objects.create(
                        applicant=new_applicant,
                        added_by=request.user,
                        amount=advance_amount
                    )

                if new_applicant.balance_amount == 0:
                    new_applicant.payment_completed = True
                    new_applicant.save()

                # ---------------- INVOICE (per-agency) ----------------
                # NOTE: requires the agency fields on accounting models.
                business = BusinessInfo.get_current(agency)

                today = date.today()
                due_date = today + timedelta(days=business.default_due_days)

                default_slab = TaxSlab.objects.filter(
                    agency=agency, is_active=True, is_default=True
                ).first()

                if default_slab:
                    tax_rate = default_slab.rate
                elif new_applicant.application_fee_amount and new_applicant.tax_amount:
                    try:
                        tax_rate = (
                            Decimal(str(new_applicant.tax_amount)) * Decimal('100.00')
                        ) / Decimal(str(new_applicant.application_fee_amount))
                    except Exception:
                        tax_rate = Decimal('0.00')
                else:
                    tax_rate = Decimal('0.00')

                # Lock the agency row so two simultaneous requests for the
                # same agency cannot generate the same invoice number.
                Agency.objects.select_for_update().get(pk=agency.pk)

                last_num = 0
                for num_str in AccountingInvoice.objects.filter(
                    agency=agency
                ).values_list('invoice_number', flat=True):
                    if num_str and re.match(r'^RI\d+$', num_str):
                        last_num = max(last_num, int(num_str[2:]))

                last_num += 1
                candidate = f"RI{last_num:05d}"
                while AccountingInvoice.objects.filter(
                    agency=agency, invoice_number=candidate
                ).exists():
                    last_num += 1
                    candidate = f"RI{last_num:05d}"

                auto_invoice = AccountingInvoice.objects.create(
                    agency=agency,
                    invoice_number=candidate,
                    applicant=new_applicant,
                    invoice_date=today,
                    due_date=due_date,
                    title='Invoice',
                    summary=f'Initial invoice for {new_applicant.application_type or "application"}',
                    po_number='',
                    notes='',
                    terms='',
                    footer=getattr(business, 'default_footer', '') or '',
                    tax_rate=tax_rate,
                    created_by=request.user,
                )

                if new_applicant.application_fee_amount and new_applicant.application_fee_amount > 0:
                    AccountingInvoiceItem.objects.create(
                        invoice=auto_invoice,
                        service=None,
                        description=f'Application fee for {new_applicant.application_type or "service"}',
                        quantity=Decimal('1.00'),
                        unit_price=Decimal(str(new_applicant.application_fee_amount)),
                        tax_rate=Decimal('0.00'),
                        is_taxable=True,
                    )

                if new_applicant.biometric_fee_amount and new_applicant.biometric_fee_amount > 0:
                    AccountingInvoiceItem.objects.create(
                        invoice=auto_invoice,
                        service=None,
                        description='Biometric fee',
                        quantity=Decimal('1.00'),
                        unit_price=Decimal(str(new_applicant.biometric_fee_amount)),
                        tax_rate=Decimal('0.00'),
                        is_taxable=False,
                    )

                if new_applicant.client_retained_amount and new_applicant.client_retained_amount > 0:
                    AccountingInvoiceItem.objects.create(
                        invoice=auto_invoice,
                        service=None,
                        description=f'Service fee for {new_applicant.application_type or "service"}',
                        quantity=Decimal('1.00'),
                        unit_price=Decimal(str(new_applicant.client_retained_amount)),
                        tax_rate=Decimal('0.00'),
                        is_taxable=False,
                    )

                auto_invoice.discount_amount = Decimal('0.00')
                auto_invoice.calculate_totals()

                # ---------------- CHECKLIST ASSIGNMENT ----------------
                for checklist in CheckList.objects.filter(agency=agency, services=application_type):
                    CheckListAssignment.objects.create(
                        item=checklist,
                        applicant=new_applicant,
                        assigned_by=request.user
                    )

            messages.success(
                request,
                f'Applicant added successfully. '
                f'Client ID is {new_applicant.client_id}. '
                f'Invoice Number is {auto_invoice.invoice_number}.'
            )
            return redirect('add_applicant')

        except Http404:
            messages.error(request, "Selected service or RCIC is not valid for your agency.")
            return redirect('add_applicant')

        except Exception:
            # Everything above is in one transaction, so nothing partial is saved.
            logger.exception("add_applicant failed (agency=%s)", agency.pk)
            messages.error(request, "Could not add the applicant. Please check the details and try again.")
            return redirect('add_applicant')

    return render(request, 'add_applicant.html', {
        'services': Services.objects.filter(agency=agency, is_active=True),
        'rcic': agency_profiles(agency, is_rcic=True),
    })


def _applicant_fields(applicant):
    applicant_fields = [
        {"label": "First Name", "value": applicant.f_name, "type": "text"},
        {"label": "Middle Name", "value": applicant.m_name, "type": "text"},
        {"label": "Last Name", "value": applicant.l_name, "type": "text"},
        {"label": "Email", "value": applicant.email, "type": "email"},
        {"label": "Phone Number", "value": applicant.phone, "type": "tel"},
        {"label": "Address", "value": applicant.address, "type": "textarea"},
        {"label": "Date of Birth", "value": applicant.dob, "type": "text"},
        {"label": "Application Type", "value": applicant.application_type, "type": "text"},
        {"label": "Amount Client Retained At (CAD)", "value": applicant.client_retained_amount, "type": "number"},
        {"label": "Taxes 13%", "value": applicant.tax_amount, "type": "number"},
        {"label": "Application Fee", "value": applicant.application_fee_amount, "type": "number"},
        {"label": "Biometric Fee", "value": applicant.biometric_fee_amount, "type": "number"},
        {"label": "Total Fee", "value": applicant.total_fee_amount, "type": "number"},
        {"label": "Advance Collected", "value": applicant.advance_amount, "type": "number"},
        {"label": "Balance Amount", "value": applicant.balance_amount, "type": "number"},
        {"label": "Status", "value": applicant.status, "type": "text"}
    ]
    if applicant.uci_number:
        applicant_fields.append({"label": "UCI Number", "value": applicant.uci_number, "type": "text"})
    if applicant.application_number:
        applicant_fields.append({"label": "Application Number", "value": applicant.application_number, "type": "text"})
    if applicant.application_expiry:
        applicant_fields.append({"label": "Application/Visa Expiry", "value": applicant.application_expiry, "type": "text"})

    select_fields = [
        {
            "label": "Biometrics",
            "name": "biometrics_request",
            "value": applicant.biometrics_request,
            "options": [
                {"value": "Letter sent", "display": "Request Letter sent to client"},
                {"value": "Completed", "display": "Biometrics Completed"}
            ]
        },
        {
            "label": "Medical",
            "name": "medical_request",
            "value": applicant.medical_request,
            "options": [
                {"value": "Letter sent", "display": "Request Letter sent to client"},
                {"value": "Completed", "display": "Medical Completed"}
            ]
        }
    ]
    return applicant_fields, select_fields


@agency_required
def view_applicant(request, id):
    applicant = get_object_or_404(agency_applicants(request.agency), id=id)
    applicant_fields, select_fields = _applicant_fields(applicant)

    return render(request, 'view_applicant.html', {
        'applicant': applicant,
        'payments': Payments.objects.filter(applicant=applicant),
        'comments': Comments.objects.filter(applicant=applicant),
        'services': Services.objects.filter(agency=request.agency),
        'checklist_assignments': CheckListAssignment.objects.filter(applicant=applicant),
        'applicant_fields': applicant_fields,
        'select_fields': select_fields,
    })


@agency_required
def delete_applicant(request):
    if request.method == "POST":
        applicant = get_object_or_404(
            agency_applicants(request.agency),
            id=request.POST.get('id')
        )
        applicant.delete()
        messages.success(request, "Application deleted Successfully!")
    return _safe_back(request, 'dashboard')


@agency_required
def edit_applicant(request, id):
    applicant = get_object_or_404(agency_applicants(request.agency), id=id)
    comments = Comments.objects.filter(applicant=applicant)
    checklist_assignments = CheckListAssignment.objects.filter(applicant=applicant)

    if request.method == 'POST':
        selected_checklists = request.POST.getlist('checklists')
        for assignment in checklist_assignments:
            assignment.completed = str(assignment.id) in selected_checklists
            assignment.save()

        comment_text = request.POST.get('add_comment')
        if comment_text:
            Comments.objects.create(
                applicant=applicant,
                added_by=request.user,
                comment=comment_text
            )

        if request.POST.get('approval') == 'approved':
            applicant.is_approved = True
            applicant.status = "Approved"
            send_status_notification(applicant, "Approved", request.user)

        elif request.POST.get('approval') == 'rejected':
            applicant.is_rejected = True
            applicant.status = "Rejected"
            send_status_notification(applicant, "Rejected", request.user)

        elif request.POST.get('submitted'):
            applicant.submitted = True
            applicant.status = "Submitted"
            send_status_notification(applicant, "Submitted", request.user)

        elif request.POST.get('ready_to_submit'):
            applicant.ready_to_submit = True
            applicant.status = "Ready To Submit"
            send_status_notification(applicant, "Application Ready to submit", request.user)

        elif request.POST.get('ready_to_review'):
            applicant.ready_to_review = True
            applicant.status = "Ready For Review"
            send_status_notification(applicant, "Ready for Review", request.user)

        elif applicant.ready_to_review and not request.POST.get('ready_to_review'):
            applicant.ready_to_review = False
            applicant.status = "Changes Required"
            send_status_notification(applicant, "Changes Required", request.user)

        elif request.POST.get('backed_out'):
            applicant.is_backedout = True
            applicant.status = "Backed out"

        biometrics_request = request.POST.get('biometrics_request')
        if biometrics_request and biometrics_request != applicant.biometrics_request:
            applicant.biometrics_request = biometrics_request
            if biometrics_request == "Letter sent":
                applicant.status = "Biometrics Letter sent to client"
            elif biometrics_request == "Completed":
                applicant.status = "Biometrics Completed"

        medical_request = request.POST.get('medical_request')
        if medical_request and medical_request != applicant.medical_request:
            applicant.medical_request = medical_request
            if medical_request == "Letter sent":
                applicant.status = "Medical Letter sent to client"
            elif medical_request == "Completed":
                applicant.status = "Medical Completed"

        if request.POST.get('application_number'):
            applicant.application_number = request.POST.get('application_number')
        if request.POST.get('uci_number'):
            applicant.uci_number = request.POST.get('uci_number')
        if request.POST.get('application_expiry'):
            applicant.application_expiry = request.POST.get('application_expiry')

        applicant.service_agreement_check = bool(request.POST.get('service_agreement_check'))
        applicant.save()

        return redirect('edit_applicant', id=applicant.id)

    applicant_fields, select_fields = _applicant_fields(applicant)

    return render(request, 'edit_applicant.html', {
        'applicant': applicant,
        'comments': comments,
        'checklist_assignments': checklist_assignments,
        'applicant_fields': applicant_fields,
        'select_fields': select_fields,
    })


def send_status_notification(applicant, status, current_user):
    """Email status changes to people in the applicant's own agency only."""
    recipients = set()

    if applicant.rcic and applicant.rcic.email:
        recipients.add(applicant.rcic.email)

    if status in ["Changes Required", "Ready To Submit", "Submitted", "Approved", "Rejected"]:
        recipients.update(
            CaseWorkerAssignment.objects.filter(applicant=applicant)
            .exclude(caseworker__email='')
            .values_list('caseworker__email', flat=True)
        )

    recipients.update(
        Profile.objects.filter(
            user_id__in=agency_user_ids(applicant.agency),
            role__in=MANAGER_ROLES,
        ).exclude(user__email='').values_list('user__email', flat=True)
    )

    recipients.discard(current_user.email)

    if not recipients:
        return

    email_body = f"""
    The following applicant's status has been updated to <b>{status}</b>:<br><br>
    <b>Client ID:</b> {applicant.client_id}<br>
    <b>Applicant Name:</b> {applicant.f_name} {applicant.m_name} {applicant.l_name}<br>
    <b>Email:</b> {applicant.email}<br>
    <b>Phone:</b> {applicant.phone}<br>
    <b>Date of Birth:</b> {applicant.dob}<br>
    <b>Address:</b> {applicant.address}<br><br>

    Please log in to the system to review the details and proceed with the necessary actions.<br><br>
    """

    NotificationService.send_email_notification(f"{status} - {applicant}", email_body, list(recipients))


@agency_required
def add_payment(request):
    if request.method != 'POST':
        return redirect('dashboard')

    try:
        amount = float(request.POST.get('amount') or 0)
        adjustment = float(request.POST.get('adjustAmount') or 0)
    except ValueError:
        messages.error(request, 'Enter valid payment amounts.')
        return _safe_back(request)

    if amount < 0 or adjustment < 0:
        messages.error(request, 'Amounts cannot be negative.')
        return _safe_back(request)

    with transaction.atomic():
        applicant = get_object_or_404(
            Applicant.objects.select_for_update().filter(agency=request.agency),
            id=request.POST.get('applicant_id')
        )

        if amount > applicant.balance_amount:
            messages.error(request, 'Payment amount cannot be greater than the balance.')
            return _safe_back(request)

        if amount > 0:
            Payments.objects.create(applicant=applicant, added_by=request.user, amount=amount)

        if adjustment > 0:
            applicant.balance_amount -= adjustment
            applicant.total_fee_amount -= adjustment
            Payments.objects.create(
                applicant=applicant,
                added_by=request.user,
                amount=(-adjustment),
                payment_method="Adjustment"
            )

        applicant.balance_amount -= amount

        if applicant.balance_amount <= 0:
            applicant.payment_completed = True

        applicant.save()

    messages.success(request, 'Payment added successfully.')
    return _safe_back(request)


# =====================================================================
# DASHBOARDS
# =====================================================================



@login_required
def dashboard(request):

    # Platform Super Admin
    if request.user.is_superuser:
        return redirect('superadmin_dashboard')

    # Any user who belongs to an active agency
    membership = AgencyMembership.objects.filter(
        user=request.user,
        is_active=True,
        agency__status='active'
    ).select_related('agency').first()

    if membership:
        return redirect('admin_dashboard')

    # Existing employee dashboards
    role = _role(request.user)

    routes = {
        'frontdesk': 'frontdesk_dashboard',
        'caseworker': 'caseworker_dashboard',
        'manager': 'manager_dashboard',
        'accountant': 'accountant_dashboard',
        'admin': 'admin_dashboard',
    }

    if role in routes:
        return redirect(routes[role])

    raise PermissionDenied("Your account has no active agency membership.")

@agency_required
def frontdesk_dashboard(request):
    return render(request, 'dashboards/frontdesk_dashboard.html', {
        'applications': agency_applicants(request.agency).filter(submitted=False)
    })


@agency_required
def caseworker_dashboard(request):
    agency = request.agency
    assigned_ids = CaseWorkerAssignment.objects.filter(
        caseworker=request.user,
        applicant__agency=agency,
    ).values_list('applicant_id', flat=True)

    applicants = agency_applicants(agency).filter(id__in=assigned_ids)
    pending_applicants = applicants.filter(submitted=False)
    today_applicants = applicants.annotate(
        added_at_date=TruncDate('added_at')
    ).filter(added_at_date=date.today()).count()

    return render(request, 'dashboards/caseworker_dashboard.html', {
        'pending_applicants': pending_applicants.count(),
        'total_applicants': applicants.count(),
        'today_applicants': today_applicants,
        'applications': pending_applicants
    })

def _management_dashboard(request):
    agency = request.agency
    applicants = agency_applicants(agency)

    today_applicants = applicants.annotate(
        added_at_date=TruncDate('added_at')
    ).filter(added_at_date=date.today()).count()

    pending_applicants = applicants.filter(submitted=False)

    subscription = getattr(agency, 'subscription', None)

    return render(request, 'dashboards/admin_dashboard.html', {
        'pending_applicants_count': pending_applicants.count(),
        'total_applicants': applicants.count(),
        'today_applicants': today_applicants,
        'pending_applicants': pending_applicants,
        'unassigned_applicants': applicants.filter(assignments__isnull=True),
        'caseworkers': agency_profiles(agency, ['caseworker', 'manager', 'admin']),
        'agency': agency,
        'subscription': subscription,
        'subscription_plan': subscription.plan if subscription else None,
    })

@agency_required
def manager_dashboard(request):
    return _management_dashboard(request)


@agency_required
def admin_dashboard(request):
    return _management_dashboard(request)


@agency_required
def accountant_dashboard(request):
    return render(request, 'dashboards/admin_dashboard.html', {"agency": request.agency})


# =====================================================================
# REPORTS & EXPORT
# =====================================================================

@agency_required
def reports(request):
    agency = request.agency
    start_date = request.GET.get('report_start_date')
    end_date = request.GET.get('report_end_date')
    caseworker_id = request.GET.get('report_caseworker')
    application_status = request.GET.get('search_application_status')

    filters = Q(is_backedout=False)

    if start_date and end_date:
        try:
            start_date = datetime.strptime(start_date, '%Y-%m-%d')
            end_date = datetime.strptime(end_date, '%Y-%m-%d')
            filters &= Q(added_at__date__range=[start_date, end_date])
        except ValueError:
            pass

    if application_status == 'pending':
        filters &= Q(submitted=False)
    elif application_status == 'submitted':
        filters &= Q(submitted=True)

    if caseworker_id:
        filters &= Q(assignments__caseworker__id=caseworker_id)

    scoped = agency_applicants(agency)

    total_applications = scoped.filter(filters).count()
    completed_applications = scoped.filter(filters, submitted=True).count()
    pending_applications = scoped.filter(filters, submitted=False).count()
    total_amount = scoped.filter(filters).aggregate(total_amount=Sum('total_fee_amount'))['total_amount']
    pending_balance = scoped.filter(filters).aggregate(pending_balance=Sum('balance_amount'))['pending_balance']
    backed_out = scoped.filter(is_backedout=True).count()
    adjustment_amount = Payments.objects.filter(
        payment_method="Adjustment",
        applicant__agency=agency,
        applicant__is_backedout=False,
    ).aggregate(adjustment_amount=Sum('amount'))['adjustment_amount']

    return render(request, 'reports.html', {
        'total_applications': total_applications,
        'completed_applications': completed_applications,
        'pending_applications': pending_applications,
        'total_amount': total_amount,
        'pending_balance': pending_balance,
        'caseworkers': agency_profiles(agency, ['caseworker', 'admin', 'manager']),
        'today': datetime.today().strftime('%Y-%m-%d'),
        'backed_out': backed_out,
        'adjustment_amount': abs(adjustment_amount or 0),
    })


@agency_required
def export_applicants_csv(request):
    agency = request.agency

    if request.method == "POST":
        start_date = request.POST.get('report_start_date')
        end_date = request.POST.get('report_end_date')
        caseworker_id = request.POST.get('report_caseworker')
        application_status = request.POST.get('search_application_status')

        filters = Q()

        if start_date and end_date:
            try:
                start_date = datetime.strptime(start_date, '%Y-%m-%d')
                end_date = datetime.strptime(end_date, '%Y-%m-%d')
                filters &= Q(added_at__date__range=[start_date, end_date])
            except ValueError:
                pass

        if application_status == 'pending':
            filters &= Q(submitted=False)
        elif application_status == 'submitted':
            filters &= Q(submitted=True)

        if caseworker_id:
            filters &= Q(assignments__caseworker__id=caseworker_id)

        queryset = agency_applicants(agency).filter(filters)
        dataset = ApplicantResource().export(queryset)

        response = HttpResponse(dataset.csv, content_type='text/csv')
        response['Content-Disposition'] = 'attachment; filename="applicants.csv"'
        return response

    return render(request, 'export.html', {
        'caseworkers': agency_profiles(agency, ['caseworker', 'admin', 'manager']),
        'today': datetime.today().strftime('%Y-%m-%d'),
    })