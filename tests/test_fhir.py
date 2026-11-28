"""Tests using FHIR resource schemas."""

from django.db import models
from fhir.resources.medication import Medication
from pydantic_djmodel.core import pydantic_to_django


def test_fhir_medication() -> None:
    """Convert real FHIR fields and accept validated medication data."""
    medication_model = pydantic_to_django(
        Medication,
        'FHIRMedication',
        __name__,
        field_names={
            'id': 'fhir_id',
            'implicitRules__ext': 'implicit_rules_ext',
            'language__ext': 'language_ext',
            'status__ext': 'status_ext',
        },
    )

    assert not medication_model.check()
    fields = medication_model._meta
    assert isinstance(fields.pk, models.AutoField)
    assert isinstance(fields.get_field('fhir_id'), models.CharField)
    assert fields.get_field('fhir_id').null
    assert isinstance(fields.get_field('status'), models.CharField)
    assert isinstance(fields.get_field('code'), models.JSONField)

    resource = Medication.model_validate(
        {
            'id': 'sample-1',
            'status': 'active',
            'code': {'text': 'Example product'},
        }
    ).model_dump(mode='json')
    record = medication_model(
        fhir_id=resource['id'],
        status=resource['status'],
        code=resource['code'],
    )
    record.full_clean()
    assert record.pk is None
    assert record.fhir_id == 'sample-1'
    assert record.status == 'active'
    assert record.code == {'text': 'Example product'}
