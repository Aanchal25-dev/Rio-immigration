from django.urls import path

from .decorators import role_required
from .views import *
from .views import landing_page

urlpatterns = [
    path('', welcome),
    path('login', login, name='login'),
    path('logout', logout, name='logout'),

    path('dashboard', dashboard, name='dashboard'),
    path('frontdesk-dashboard', role_required('frontdesk')(frontdesk_dashboard), name='frontdesk_dashboard'),
    path('caseworker-dashboard', role_required('caseworker')(caseworker_dashboard), name='caseworker_dashboard'),
    path('manager-dashboard', role_required('manager')(manager_dashboard), name='manager_dashboard'),
    path('accountant-dashboard', role_required('accountant')(accountant_dashboard), name='accountant_dashboard'),
    path('admin-dashboard', admin_dashboard, name='admin_dashboard'),

    path('add-applicant', role_required('admin', 'manager', 'frontdesk')(add_applicant), name="add_applicant"),
    path('check-email', check_email, name="check_email"),
    path('check-phone', check_phone, name="check_phone"),

    path('users', role_required('admin')(users), name="users"),

    path('settings', settings, name="settings"),
    path('my-applications', role_required('admin', 'caseworker', 'manager')(my_applications), name="my_applications"),

    path('ready-for-review', role_required('admin', 'manager')(ready_for_review), name="ready_for_review"),
    path('pending-applications', role_required('admin', 'manager', 'caseworker')(pending_applications), name="pending_applications"),
    path('submitted-applications', role_required('admin', 'manager', 'caseworker')(submitted_applications),
         name='submitted_applications'),
    path('unassigned-applications', role_required('admin', 'manager')(unassigned_applications), name='unassigned_applications'),
    path('assign-caseworker', role_required('admin', 'manager')(assign_caseworker), name='assign_caseworker'),
    path('completed-applications', role_required('admin', 'caseworker', 'manager')(completed_applications), name="completed_applications"),
    path('accepted-applications', role_required('admin', 'manager')(accepted_applications), name="accepted_applications"),
    path('rejected-applications', role_required('admin', 'manager')(rejected_applications), name="rejected_applications"),
    path('search-applications', search_applications, name="search_applications"),

    path('services', services, name="services"),
    path('get-service-checklist/', get_service_checklist, name='get_service_checklist'),

    path('check-list', role_required('admin', 'manager')(check_list), name="check_list"),
    path('deactivate-service', role_required('admin')(deactivate_service), name="deactivate_service"),

    path('applicant/<int:id>', view_applicant, name="view_applicant"),
    path('applicant/<int:id>/edit', role_required('admin', 'caseworker', 'manager')(edit_applicant), name="edit_applicant"),
    path('delete-applicant', role_required('admin')(delete_applicant), name="delete_applicant"),
    path('add-payment', role_required('admin', 'manager')(add_payment),
         name="add_payment"),

    path('reports', role_required('admin', 'manager')(reports), name="reports"),
    path('export-applicants', role_required('admin', 'manager')(export_applicants_csv), name='export_applicants'),

    # Accounting Urls
    path('', role_required('accountant', 'admin', 'manager')(accountant_dashboard), name='accountant_dashboard'),

     path(
    'agency-register/',
    agency_register,
    name='agency_register'
     ),

     path('manage-agencies/', manage_agencies, name='manage_agencies'),
     path(
    'manage-agencies/<int:agency_id>/',
    agency_detail,
    name='agency_detail'
     ),
     path('superadmin-dashboard/', superadmin_dashboard, name='superadmin_dashboard'),
     path('subscription-plans/', manage_subscription_plans, name='manage_subscription_plans'),
     path('subscription-plans/create/', create_subscription_plan, name='create_subscription_plan'),
     path('subscription-plans/<int:plan_id>/edit/', edit_subscription_plan, name='edit_subscription_plan'),
     path('subscription-plans/<int:plan_id>/delete/', delete_subscription_plan, name='delete_subscription_plan'),

     path('agency-subscriptions/', manage_agency_subscriptions, name='manage_agency_subscriptions'),
     path('agency-subscriptions/assign/', assign_agency_subscription, name='assign_agency_subscription'),
     path('agency-subscriptions/<int:subscription_id>/edit/', edit_agency_subscription, name='edit_agency_subscription'),
     path('agency-subscriptions/<int:subscription_id>/cancel/', delete_agency_subscription, name='delete_agency_subscription'),
     path('agencies/<int:agency_id>/subscription/', view_agency_subscription, name='view_agency_subscription'),

     path('my-subscription/', agency_subscription, name='agency_subscription'),

     path('update-agency-status/<int:agency_id>/',update_agency_status,name='update_agency_status'),
     path('platform-users/', platform_users, name='platform_users'),
     path('all-applicants/', all_applicants, name='all_applicants'),
     path('platform-reports/', platform_reports, name='platform_reports'),
     path('platform-users/<int:user_id>/edit/', platform_edit_user, name='platform_edit_user'),
     path('platform-users/<int:user_id>/delete/', platform_delete_user, name='platform_delete_user'),

     path('all-applicants/<int:applicant_id>/edit/', platform_edit_applicant, name='platform_edit_applicant'),
     path('all-applicants/<int:applicant_id>/delete/', platform_delete_applicant, name='platform_delete_applicant'),
     path('welcome/', landing_page, name='landing_page'),
]
