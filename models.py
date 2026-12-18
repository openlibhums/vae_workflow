from django.conf import settings
from django.db import models
from django.utils import timezone

from core.model_utils import AbstractSiteChild


CLAIM_STATUS_CHOICES = (
    ('pending', 'Pending'),
    ('confirmed', 'Confirmed'),
    ('rejected', 'Rejected'),
    ('withdrawn', 'Withdrawn'),
)


class VAEPoolMember(AbstractSiteChild, models.Model):
    """Tracks which accounts are in the VAE pool for a given journal."""
    SITE_LOOKUP_KEY = "journal"

    journal = models.ForeignKey(
        'journal.Journal',
        on_delete=models.CASCADE,
    )
    account = models.ForeignKey(
        'core.Account',
        on_delete=models.CASCADE,
        related_name='vae_pool_memberships',
    )
    added = models.DateTimeField(default=timezone.now)
    added_by = models.ForeignKey(
        'core.Account',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='vae_pool_additions',
    )

    class Meta:
        unique_together = ('journal', 'account')
        ordering = ('account__last_name', 'account__first_name')

    def __str__(self):
        return '{} — {}'.format(self.journal.code, self.account.full_name())


class EditorClaim(models.Model):
    """A VAE's claim on an article."""
    article = models.ForeignKey(
        'submission.Article',
        on_delete=models.CASCADE,
        related_name='vae_claims',
    )
    claimed_by = models.ForeignKey(
        'core.Account',
        on_delete=models.CASCADE,
        related_name='vae_claims_made',
    )
    date_claimed = models.DateTimeField(default=timezone.now)
    status = models.CharField(
        max_length=20,
        choices=CLAIM_STATUS_CHOICES,
        default='pending',
    )
    notes = models.TextField(
        blank=True,
        default='',
        help_text='Optional notes from the VAE about why they are claiming this article.',
    )
    date_resolved = models.DateTimeField(null=True, blank=True)
    resolved_by = models.ForeignKey(
        'core.Account',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='vae_claims_resolved',
    )

    class Meta:
        ordering = ('date_claimed',)

    def __str__(self):
        return 'Claim by {} on article #{} ({})'.format(
            self.claimed_by.full_name(),
            self.article.pk,
            self.status,
        )

    def resolve(self, status, resolved_by):
        self.status = status
        self.date_resolved = timezone.now()
        self.resolved_by = resolved_by
        self.save()


class ArticlePoolAvailability(models.Model):
    """Tracks whether an article has been made available to the VAE pool."""
    article = models.OneToOneField(
        'submission.Article',
        on_delete=models.CASCADE,
        related_name='pool_availability',
    )
    available = models.BooleanField(default=False)
    made_available_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='pool_availabilities_made',
    )
    date_made_available = models.DateTimeField(null=True, blank=True)
    date_last_notified = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return 'Pool availability for article #{} ({})'.format(
            self.article_id,
            'available' if self.available else 'unassigned',
        )


LINK_TYPE_CHOICES = (
    ('', 'None'),
    ('metadata', 'Review metadata'),
    ('files', 'Review files'),
    ('assign_editor', 'Assign Editor'),
    ('preprint', 'Create preprint'),
    ('notify_vaes', 'Notify VAEs'),
)


class ChecklistStep(AbstractSiteChild, models.Model):
    SITE_LOOKUP_KEY = "journal"

    journal = models.ForeignKey(
        'journal.Journal',
        on_delete=models.CASCADE,
        related_name='vae_checklist_steps',
    )
    label = models.CharField(max_length=255)
    help_text = models.CharField(max_length=500, blank=True, default='')
    link_type = models.CharField(
        max_length=50,
        choices=LINK_TYPE_CHOICES,
        blank=True,
        default='',
    )
    order = models.PositiveIntegerField(default=0)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ('order', 'pk')

    def __str__(self):
        return '{} — {}'.format(self.journal.code, self.label)


class ChecklistCompletion(models.Model):
    article = models.ForeignKey(
        'submission.Article',
        on_delete=models.CASCADE,
        related_name='vae_checklist_completions',
    )
    step = models.ForeignKey(
        ChecklistStep,
        on_delete=models.CASCADE,
        related_name='completions',
    )
    completed = models.BooleanField(default=False)
    completed_by = models.ForeignKey(
        'core.Account',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    date_completed = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = ('article', 'step')

    def __str__(self):
        return 'Step "{}" for article #{} ({})'.format(
            self.step.label,
            self.article_id,
            'done' if self.completed else 'pending',
        )
