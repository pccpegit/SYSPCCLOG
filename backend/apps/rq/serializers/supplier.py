from rest_framework import serializers
from apps.rq.models import Supplier


class SupplierSerializer(serializers.ModelSerializer):
    class Meta:
        model = Supplier
        fields = '__all__'
        read_only_fields = ['created_at']

    def validate_ruc(self, value):
        # SYSPCC-050: logistics staff now registers suppliers from the quotation
        # form, so the format the screen asks for is enforced here too.
        value = (value or '').strip()
        if len(value) != 11 or not (value.isascii() and value.isdigit()):
            raise serializers.ValidationError('El RUC debe tener 11 dígitos.')
        return value
