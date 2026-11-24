from collections import OrderedDict

from django.db.models import Q
from django.shortcuts import render, get_object_or_404, redirect, reverse
from django.urls import NoReverseMatch
from django.contrib import messages

from events import logic as event_logic
from review import logic as review_logic
from review import models as review_models
from security import decorators
from submission import models as submission_models

from utils import plugins as plugin_utils
from plugins.vae_workflow import forms, logic, models, plugin_settings
from plugins.vae_workflow.security import editor_or_vae_required


@decorators.has_journal
@decorators.editor_user_required
def manager(request):
    """Plugin settings and VAE pool management."""
    pool_members = models.VAEPoolMember.objects.filter(
        journal=request.journal,
    ).select_related('account', 'added_by')

    add_form = forms.AddPoolMemberForm(journal=request.journal)

    logic.ensure_default_checklist_steps(request.journal)
    checklist_formset = forms.ChecklistStepFormSet(
        queryset=models.ChecklistStep.objects.filter(journal=request.journal),
    )

    if request.method == 'POST':
        if 'add_member' in request.POST:
            add_form = forms.AddPoolMemberForm(
                request.POST,
                journal=request.journal,
            )
            if add_form.is_valid():
                account = add_form.cleaned_data['account']
                models.VAEPoolMember.objects.get_or_create(
                    journal=request.journal,
                    account=account,
                    defaults={'added_by': request.user},
                )
                messages.success(
                    request,
                    '{} added to the VAE pool.'.format(account.full_name()),
                )
                return redirect(reverse('vae_manager'))

        elif 'remove_member' in request.POST:
            member_id = request.POST.get('remove_member')
            try:
                member = models.VAEPoolMember.objects.get(
                    pk=member_id,
                    journal=request.journal,
                )
                name = member.account.full_name()
                member.delete()
                messages.success(
                    request,
                    '{} removed from the VAE pool.'.format(name),
                )
            except models.VAEPoolMember.DoesNotExist:
                messages.error(request, 'Pool member not found.')
            return redirect(reverse('vae_manager'))

        elif 'save_checklist' in request.POST:
            checklist_formset = forms.ChecklistStepFormSet(
                request.POST,
                queryset=models.ChecklistStep.objects.filter(
                    journal=request.journal,
                ),
            )
            if checklist_formset.is_valid():
                steps = checklist_formset.save(commit=False)
                for step in steps:
                    step.journal = request.journal
                    step.save()
                for step in checklist_formset.deleted_objects:
                    step.delete()
                messages.success(request, 'Checklist steps updated.')
                return redirect(reverse('vae_manager'))

        elif 'reset_checklist' in request.POST:
            models.ChecklistStep.objects.filter(
                journal=request.journal,
            ).delete()
            logic.ensure_default_checklist_steps(request.journal)
            messages.success(request, 'Checklist steps reset to defaults.')
            return redirect(reverse('vae_manager'))

    template = 'vae_workflow/manager.html'
    context = {
        'pool_members': pool_members,
        'add_form': add_form,
        'checklist_formset': checklist_formset,
    }
    return render(request, template, context)


VAE_VISIBLE_STAGES = [
    plugin_settings.STAGE,
    submission_models.STAGE_UNASSIGNED,
    submission_models.STAGE_ASSIGNED,
    submission_models.STAGE_UNDER_REVIEW,
    submission_models.STAGE_UNDER_REVISION,
]


OVERVIEW_STAGE_LABELS = OrderedDict([
    (plugin_settings.STAGE, 'VAE Claiming'),
    (submission_models.STAGE_UNASSIGNED, 'Unassigned'),
    (submission_models.STAGE_ASSIGNED, 'Assigned'),
    (submission_models.STAGE_UNDER_REVIEW, 'Under Review'),
    (submission_models.STAGE_UNDER_REVISION, 'Under Revision'),
])


def claimable_articles(journal):
    """
    Released to the pool, unclaimed and in a stage the article view
    accepts claims in. Pre-review revisions can leave an article in a
    review stage.
    """
    confirmed_article_ids = models.EditorClaim.objects.filter(
        article__journal=journal,
        status='confirmed',
    ).values_list('article_id', flat=True)
    return submission_models.Article.objects.filter(
        journal=journal,
        stage__in=VAE_VISIBLE_STAGES,
        pool_availability__available=True,
    ).exclude(
        pk__in=confirmed_article_ids,
    )


def dashboard_counts(journal):
    """Counts used by the editor dashboard card."""
    articles = submission_models.Article.objects.filter(
        journal=journal,
        stage=plugin_settings.STAGE,
    ).select_related('pool_availability')

    awaiting = articles.exclude(pool_availability__available=True).count()
    available = claimable_articles(journal).count()
    confirmed = models.EditorClaim.objects.filter(
        article__journal=journal,
        status='confirmed',
    ).values('article').distinct().count()

    return {
        'awaiting_release': awaiting,
        'available_to_claim': available,
        'confirmed_claims': confirmed,
    }


def user_dashboard_counts(user, journal):
    """Counts for an individual VAE pool member's dashboard card."""
    available = claimable_articles(journal).exclude(
        vae_claims__claimed_by=user,
        vae_claims__status__in=('pending', 'confirmed'),
    ).count()

    my_pending = models.EditorClaim.objects.filter(
        article__journal=journal,
        claimed_by=user,
        status='pending',
    ).count()

    my_confirmed = models.EditorClaim.objects.filter(
        article__journal=journal,
        claimed_by=user,
        status='confirmed',
    ).count()

    return {
        'available_to_claim': available,
        'my_pending': my_pending,
        'my_confirmed': my_confirmed,
    }


@decorators.has_journal
@editor_or_vae_required
def articles(request):
    """
    HANDSHAKE_URL — lists articles relevant to the VAE workflow.

    Shows articles in the VAE claiming stage or any review/revision stage
    that do not yet have a confirmed VAE claim.

    VAEs in the pool see articles available to claim plus their own claims.
    Non-pool editors (HE) see all articles with their claim summaries.
    """
    confirmed_article_ids = models.EditorClaim.objects.filter(
        article__journal=request.journal,
        status='confirmed',
    ).values_list('article_id', flat=True)

    articles_in_stage = submission_models.Article.objects.filter(
        journal=request.journal,
        stage__in=VAE_VISIBLE_STAGES,
    ).exclude(
        pk__in=confirmed_article_ids,
    ).prefetch_related('vae_claims').select_related('pool_availability')

    unassigned_articles = articles_in_stage.filter(
        stage=plugin_settings.STAGE,
    ).exclude(
        pool_availability__available=True,
    )
    claiming_articles = articles_in_stage.filter(
        pool_availability__available=True,
    )

    user_in_pool = logic.user_is_in_pool(request.user, request.journal)
    is_editor = (
        request.user.is_editor(request)
        or request.user.is_staff
        or request.user.is_journal_manager(request.journal)
    )

    my_claimed_articles = submission_models.Article.objects.none()
    if not is_editor and user_in_pool:
        my_claimed_article_ids = models.EditorClaim.objects.filter(
            article__journal=request.journal,
            claimed_by=request.user,
            status__in=('pending', 'confirmed'),
        ).values_list('article_id', flat=True)
        my_claimed_articles = submission_models.Article.objects.filter(
            pk__in=my_claimed_article_ids,
        ).exclude(
            pk__in=claiming_articles.values_list('pk', flat=True),
        ).prefetch_related('vae_claims').select_related('pool_availability')

    template = 'vae_workflow/articles.html'
    context = {
        'articles_in_stage': articles_in_stage,
        'unassigned_articles': unassigned_articles,
        'claiming_articles': claiming_articles,
        'my_claimed_articles': my_claimed_articles,
        'user_in_pool': user_in_pool,
        'is_editor': is_editor,
    }
    return render(request, template, context)


@decorators.has_journal
@editor_or_vae_required
def article(request, article_id):
    """
    JUMP_URL — claim management page for a single article.

    VAEs can claim or withdraw. HE can confirm or reject individual claims.
    When HE confirms, the VAE is assigned as section editor and the workflow advances.
    """
    article_obj = get_object_or_404(
        submission_models.Article,
        pk=article_id,
        journal=request.journal,
    )

    availability, _ = models.ArticlePoolAvailability.objects.get_or_create(
        article=article_obj,
    )

    in_claiming_stage = article_obj.stage == plugin_settings.STAGE
    claimable_stage = article_obj.stage in VAE_VISIBLE_STAGES
    claims = article_obj.vae_claims.select_related('claimed_by', 'resolved_by')
    user_claim = (
        claims.filter(claimed_by=request.user, status='confirmed').first()
        or claims.filter(claimed_by=request.user, status='pending').first()
        or claims.filter(claimed_by=request.user).order_by('-date_claimed').first()
    )
    user_in_pool = logic.user_is_in_pool(request.user, request.journal)
    can_claim = logic.article_is_claimable(article_obj, request.user, request.journal)
    existing_claim = logic.confirmed_claim(article_obj)

    is_editor = (
        request.user.is_editor(request)
        or request.user.is_staff
        or request.user.is_journal_manager(request.journal)
    )
    can_assign_editor = is_editor
    assign_editor_form = forms.AssignEditorForm(
        article=article_obj,
        journal=request.journal,
    )
    editor_assignments = review_models.EditorAssignment.objects.filter(
        article=article_obj,
    ).select_related('editor').order_by('assigned')

    claim_form = forms.ClaimForm()

    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'advance' and existing_claim and in_claiming_stage:
            logic.ensure_review_round(article_obj)
            messages.success(
                request,
                'Article advancing to next stage with {} as handling editor.'.format(
                    existing_claim.claimed_by.full_name()
                ),
            )
            kwargs = {
                'handshake_url': 'vae_articles',
                'request': request,
                'article': article_obj,
                'switch_stage': True,
            }
            return event_logic.Events.raise_event(
                event_logic.Events.ON_WORKFLOW_ELEMENT_COMPLETE,
                task_object=article_obj,
                **kwargs,
            )

        elif action == 'reset' and existing_claim:
            logic.rescind_confirmed_claim(existing_claim, request.user)
            messages.success(
                request,
                'Claim removed. The article is now open for claiming.',
            )
            return redirect(reverse('vae_article', kwargs={'article_id': article_id}))

        elif action == 'rescind':
            if user_claim and user_claim.status == 'confirmed':
                logic.rescind_confirmed_claim(user_claim, request.user)
                messages.success(
                    request,
                    'Your claim has been rescinded.',
                )
                return redirect(reverse('vae_article', kwargs={'article_id': article_id}))

        elif action == 'claim' and can_claim and claimable_stage:
            claim_form = forms.ClaimForm(request.POST)
            if claim_form.is_valid():
                new_claim = claim_form.save(commit=False)
                new_claim.article = article_obj
                new_claim.claimed_by = request.user
                new_claim.save()
                logic.notify_claim(request, new_claim)
                messages.success(request, 'You have claimed this article.')
                return redirect(reverse('vae_article', kwargs={'article_id': article_id}))

        elif action == 'withdraw':
            if user_claim and user_claim.status == 'pending':
                user_claim.resolve('withdrawn', request.user)
                logic.notify_withdrawn(request, user_claim)
                messages.success(request, 'Your claim has been withdrawn.')
                return redirect(reverse('vae_article', kwargs={'article_id': article_id}))

        elif action == 'confirm' and claimable_stage:
            claim_id = request.POST.get('claim_id')
            try:
                claim_to_confirm = article_obj.vae_claims.get(
                    pk=claim_id,
                    status='pending',
                )
                other_pending = list(
                    article_obj.vae_claims.filter(status='pending').exclude(pk=claim_to_confirm.pk)
                )
                logic.confirm_claim(claim_to_confirm, request.user)
                logic.notify_confirmed(request, claim_to_confirm)
                for other in other_pending:
                    other.refresh_from_db()
                    logic.notify_rejected(request, other)
                messages.success(
                    request,
                    '{} confirmed as handling editor. Article moved to review.'.format(
                        claim_to_confirm.claimed_by.full_name()
                    ),
                )
                return event_logic.Events.raise_event(
                    event_logic.Events.ON_WORKFLOW_ELEMENT_COMPLETE,
                    task_object=article_obj,
                    handshake_url='vae_articles',
                    request=request,
                    article=article_obj,
                    switch_stage=True,
                )
            except models.EditorClaim.DoesNotExist:
                messages.error(request, 'Claim not found.')
                return redirect(reverse('vae_article', kwargs={'article_id': article_id}))

        elif action == 'request_revision' and is_editor:
            logic.ensure_review_round(article_obj)
            return redirect(
                reverse(
                    'review_request_revisions',
                    kwargs={'article_id': article_obj.pk},
                )
            )

        elif action == 'notify_vaes' and in_claiming_stage:
            logic.notify_vaes_pool(request, article_obj)
            messages.success(request, 'All VAEs in the pool have been notified.')
            return redirect(reverse('vae_article', kwargs={'article_id': article_id}))

        elif action == 'make_available':
            has_editor = review_models.EditorAssignment.objects.filter(
                article=article_obj,
            ).exists()
            if not has_editor:
                messages.error(
                    request,
                    'An editor must be assigned before this article can be '
                    'made available to the VAE pool.',
                )
            elif not logic.has_preprint(article_obj):
                messages.error(
                    request,
                    'A preprint must be published via Isolinear before this '
                    'article can be released to the VAE pool.',
                )
            else:
                logic.make_available_for_pool(
                    article_obj,
                    request.user,
                    request,
                )
                messages.success(
                    request,
                    'Article made available to the VAE pool.',
                )
            return redirect(reverse('vae_article', kwargs={'article_id': article_id}))

        elif action == 'assign_editor' and can_assign_editor:
            assign_editor_form = forms.AssignEditorForm(
                request.POST,
                article=article_obj,
                journal=request.journal,
            )
            if assign_editor_form.is_valid():
                editor = assign_editor_form.cleaned_data['editor']
                review_logic.assign_editor(
                    article_obj,
                    editor,
                    'editor',
                    request,
                )
                messages.success(
                    request,
                    '{} assigned as Editor.'.format(editor.full_name()),
                )
            return redirect(reverse('vae_article', kwargs={'article_id': article_id}))

        elif action == 'reject':
            claim_id = request.POST.get('claim_id')
            try:
                claim_to_reject = article_obj.vae_claims.get(
                    pk=claim_id,
                    status='pending',
                )
                reject_message = request.POST.get(
                    'reject{}-message'.format(claim_id),
                    request.POST.get('message', ''),
                ).strip()
                claim_to_reject.resolve('rejected', request.user)
                logic.notify_rejected(
                    request,
                    claim_to_reject,
                    custom_message=reject_message or None,
                )
                messages.success(
                    request,
                    'Claim from {} rejected.'.format(claim_to_reject.claimed_by.full_name()),
                )
            except models.EditorClaim.DoesNotExist:
                messages.error(request, 'Claim not found.')
            return redirect(reverse('vae_article', kwargs={'article_id': article_id}))

    isolinear_url = None
    if plugin_utils.check_plugin_exists('isolinear'):
        try:
            isolinear_url = reverse(
                'isolinear_publish_preprint',
                kwargs={'article_id': article_obj.pk},
            )
        except NoReverseMatch:
            pass

    checklist_items = logic.get_checklist_with_completions(
        request.journal,
        article_obj,
        isolinear_url=isolinear_url,
    )

    pending_reject_forms = []
    if is_editor:
        from utils import render_template, setting_handler
        pending_claims = claims.filter(status='pending')
        if pending_claims.exists():
            template_text = setting_handler.get_setting(
                'plugin:vae_workflow',
                'vae_rejected_notification',
                request.journal,
            ).processed_value
            for pending_claim in pending_claims:
                default_message = render_template.get_message_content(
                    request,
                    {'claim': pending_claim},
                    template_text,
                    template_is_setting=True,
                )
                pending_reject_forms.append({
                    'claim': pending_claim,
                    'reject_form': forms.RejectClaimForm(
                        initial={'message': default_message},
                        prefix='reject{}'.format(pending_claim.pk),
                    ),
                })

    template = 'vae_workflow/article.html'
    context = {
        'article': article_obj,
        'availability': availability,
        'in_claiming_stage': in_claiming_stage,
        'claimable_stage': claimable_stage,
        'claims': claims,
        'user_claim': user_claim,
        'user_in_pool': user_in_pool,
        'can_claim': can_claim,
        'claim_form': claim_form,
        'existing_claim': existing_claim,
        'is_editor': is_editor,
        'can_assign_editor': can_assign_editor,
        'assign_editor_form': assign_editor_form,
        'editor_assignments': editor_assignments,
        'isolinear_url': isolinear_url,
        'checklist_items': checklist_items,
        'pending_reject_forms': pending_reject_forms,
    }
    return render(request, template, context)


@decorators.has_journal
@decorators.editor_user_required
def overview(request):
    """
    Senior editor overview of every article in or through the VAE workflow.

    Shows articles grouped by stage so editors can see at a glance which
    articles are awaiting release, which are being claimed, and which
    have been confirmed and are progressing.
    """
    articles = submission_models.Article.objects.filter(
        journal=request.journal,
    ).filter(
        Q(vae_claims__isnull=False)
        | Q(pool_availability__available=True),
    ).distinct().select_related(
        'section', 'pool_availability',
    ).prefetch_related(
        'vae_claims__claimed_by',
        'vae_claims__resolved_by',
    )

    grouped = OrderedDict(
        (label, []) for label in OVERVIEW_STAGE_LABELS.values()
    )
    grouped['Other'] = []

    for article in articles:
        label = OVERVIEW_STAGE_LABELS.get(article.stage, 'Other')
        grouped[label].append(article)

    grouped_articles = [
        (label, items) for label, items in grouped.items() if items
    ]

    template = 'vae_workflow/overview.html'
    context = {
        'grouped_articles': grouped_articles,
        'total_articles': sum(len(items) for _, items in grouped_articles),
    }
    return render(request, template, context)
