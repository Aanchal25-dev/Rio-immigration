
from django.db import models
from simple_history.models import HistoricalRecords
from django.contrib.auth.models import User


class UserProxy(User):
    class Meta:
        proxy = True

    def __str__(self):
        return f'{self.first_name} {self.last_name} ({self.email})'


class Profile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE)

    ROLE_CHOICES = [
        ('frontdesk', 'Front Desk'),
        ('caseworker', 'Caseworker'),
        ('manager', 'Manager'),
        ('accountant', 'Accountant'),
        ('admin', 'Admin'),
    ]

    role = models.CharField(max_length=20, choices=ROLE_CHOICES)
    is_rcic = models.BooleanField(default=False)


class Applicant(models.Model):
    client_id = models.CharField(max_length=100)

    agency = models.ForeignKey(
        'Agency',
        on_delete=models.PROTECT,
        related_name='applicants',
        null=True,
        blank=True,
    )

    f_name = models.CharField(max_length=100, blank=True, null=True)
    m_name = models.CharField(max_length=100, blank=True, null=True)
    l_name = models.CharField(max_length=100, blank=True, null=True)
    email = models.EmailField(blank=True, null=True)
    phone = models.BigIntegerField(blank=True, null=True)
    address = models.TextField(blank=True, null=True)
    dob = models.DateField(blank=True, null=True)
    application_type = models.CharField(max_length=100, blank=True, null=True)
    client_retained_amount = models.FloatField(blank=True, null=True)
    tax_amount = models.FloatField(blank=True, null=True)
    application_fee_amount = models.FloatField(blank=True, null=True)
    biometric_fee_amount = models.FloatField(blank=True, null=True)
    total_fee_amount = models.FloatField(blank=True, null=True)
    balance_amount = models.FloatField(blank=True, null=True)
    advance_amount = models.FloatField(blank=True, null=True)
    ready_to_submit = models.BooleanField(default=False)
    ready_to_review = models.BooleanField(default=False)
    submitted = models.BooleanField(default=False)
    payment_completed = models.BooleanField(default=False)
    status = models.CharField(max_length=100, blank=True, null=True)
    is_approved = models.BooleanField(default=False)
    is_rejected = models.BooleanField(default=False)
    added_by = models.ForeignKey(User, on_delete=models.CASCADE, related_name='applicant')
    r_f_name = models.CharField(max_length=100, blank=True, null=True)
    r_m_name = models.CharField(max_length=100, blank=True, null=True)
    r_l_name = models.CharField(max_length=100, blank=True, null=True)
    rcic = models.ForeignKey(User, on_delete=models.CASCADE, related_name='rcic')
    added_at = models.DateTimeField(auto_now_add=True)
    service_agreement = models.FileField(upload_to='agreements/', blank=True, null=True)
    is_backedout = models.BooleanField(default=False)
    uci_number = models.CharField(max_length=100, blank=True, null=True)
    application_number = models.CharField(max_length=100, blank=True, null=True)
    application_expiry = models.DateField(blank=True, null=True)
    biometrics_request = models.CharField(max_length=100, blank=True, null=True)
    medical_request = models.CharField(max_length=100, blank=True, null=True)
    service_agreement_check = models.BooleanField(default=False)
    history = HistoricalRecords()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['agency', 'client_id'],
                name='uniq_applicant_client_per_agency',
            )
        ]

    def __str__(self):
        return f'{self.f_name} ({self.client_id})'


class CaseWorkerAssignment(models.Model):
    applicant = models.ForeignKey(Applicant, on_delete=models.CASCADE, related_name='assignments')
    caseworker = models.ForeignKey(User, on_delete=models.CASCADE, related_name='assignments')
    assigned_by = models.ForeignKey(User, on_delete=models.CASCADE, related_name='assignments_assigned')
    assigned_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'{self.caseworker} assigned to {self.applicant}'


class Payments(models.Model):
    applicant = models.ForeignKey(Applicant, on_delete=models.CASCADE, related_name='payments')
    added_by = models.ForeignKey(User, on_delete=models.CASCADE, related_name='payments')
    added_at = models.DateTimeField(auto_now_add=True)
    amount = models.FloatField()
    payment_method = models.CharField(max_length=100, blank=True, null=True)
    transaction_id = models.CharField(max_length=100, blank=True, null=True)
    paid_date = models.DateTimeField(blank=True, null=True)
    comments = models.TextField(blank=True, null=True)


class Comments(models.Model):
    applicant = models.ForeignKey(Applicant, on_delete=models.CASCADE, related_name='comments')
    added_by = models.ForeignKey(User, on_delete=models.CASCADE, related_name='comments')
    added_at = models.DateTimeField(auto_now_add=True)
    comment = models.TextField(blank=True, null=True)


class Services(models.Model):
    agency = models.ForeignKey(
        'Agency',
        on_delete=models.PROTECT,
        related_name='services',
        null=True,
        blank=True,
    )

    name = models.CharField(max_length=100)
    application_fee = models.FloatField()
    bio_metric_fee = models.FloatField()
    is_active = models.BooleanField(default=True)
    check_list = models.FileField(upload_to='Services_Checklist/', blank=True, null=True)

    def __str__(self):
        return self.name


class CheckList(models.Model):
    agency = models.ForeignKey(
        'Agency',
        on_delete=models.PROTECT,
        related_name='checklists',
        null=True,
        blank=True,
    )

    name = models.CharField(max_length=100)
    added_by = models.ForeignKey(User, on_delete=models.CASCADE, related_name='check_list')
    services = models.ManyToManyField(Services, related_name='checklist_items')
    added_at = models.DateTimeField(auto_now_add=True)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.name


class CheckListAssignment(models.Model):
    item = models.ForeignKey(CheckList, on_delete=models.CASCADE, related_name='check_list_item')
    applicant = models.ForeignKey(Applicant, on_delete=models.CASCADE, related_name='check_list_assignments')
    assigned_by = models.ForeignKey(User, on_delete=models.CASCADE, related_name='check_list_assignment')
    added_at = models.DateTimeField(auto_now_add=True)
    completed = models.BooleanField(default=False)

    def __str__(self):
        return f'{self.item.name} for {self.applicant.client_id}'


# ==========================================
# SAAS MODELS
# ==========================================

class Agency(models.Model):

    STATUS_CHOICES = [
        ('active', 'Active'),
        ('inactive', 'Inactive'),
        ('suspended', 'Suspended'),
    ]

    name = models.CharField(max_length=200)
    email = models.EmailField(unique=True)
    phone = models.CharField(max_length=30, blank=True, null=True)
    address = models.TextField(blank=True, null=True)

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='active'
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name


class AgencyMembership(models.Model):

    ROLE_CHOICES = [
        ('owner', 'Owner'),
        ('admin', 'Admin'),
        ('employee', 'Employee'),
    ]

    agency = models.ForeignKey(
        Agency,
        on_delete=models.CASCADE,
        related_name='memberships'
    )

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='agency_memberships'
    )

    role = models.CharField(
        max_length=20,
        choices=ROLE_CHOICES,
        default='employee'
    )

    is_active = models.BooleanField(default=True)
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('agency', 'user')

    def __str__(self):
        return f'{self.user.username} - {self.agency.name} ({self.role})'


# ==========================================
# SUBSCRIPTION MODELS
# ==========================================

class SubscriptionPlan(models.Model):
    """Platform subscription plans available to agencies."""

    name = models.CharField(max_length=100, unique=True)
    code = models.SlugField(max_length=50, unique=True)
    description = models.TextField(blank=True)

    monthly_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default="0.00"
    )
    yearly_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default="0.00"
    )
    currency = models.CharField(max_length=3, default="CAD")

    # NULL means unlimited.
    max_users = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Leave blank for unlimited users."
    )
    max_applicants = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Leave blank for unlimited applicants."
    )

    trial_days = models.PositiveSmallIntegerField(default=0)

    # Example: {"reports": true, "accounting": true}
    features = models.JSONField(default=dict, blank=True)

    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort_order", "monthly_price", "name"]

    def __str__(self):
        return self.name


class AgencySubscription(models.Model):
    """The current subscription assigned to an individual agency."""

    STATUS_CHOICES = [
        ("trial", "Trial"),
        ("active", "Active"),
        ("past_due", "Past Due"),
        ("expired", "Expired"),
        ("cancelled", "Cancelled"),
    ]

    BILLING_CYCLE_CHOICES = [
        ("monthly", "Monthly"),
        ("yearly", "Yearly"),
    ]

    agency = models.OneToOneField(
        "Agency",
        on_delete=models.CASCADE,
        related_name="subscription"
    )

    plan = models.ForeignKey(
        SubscriptionPlan,
        on_delete=models.PROTECT,
        related_name="agency_subscriptions"
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="trial"
    )

    billing_cycle = models.CharField(
        max_length=10,
        choices=BILLING_CYCLE_CHOICES,
        default="monthly"
    )

    trial_started_at = models.DateTimeField(null=True, blank=True)
    trial_ends_at = models.DateTimeField(null=True, blank=True)

    current_period_start = models.DateTimeField(null=True, blank=True)
    current_period_end = models.DateTimeField(null=True, blank=True)

    cancel_at_period_end = models.BooleanField(default=False)

    assigned_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="agency_subscriptions_assigned"
    )

    notes = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.agency.name} - {self.plan.name} ({self.status})"
