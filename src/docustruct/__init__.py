"""DocuStruct: extracción estructurada de facturas españolas con VLM local.

Pipeline: intake (API/cola) -> preprocesado (PDF->imágenes) -> extracción VLM
(JSON conforme a esquema) -> validación determinista (NIF, cuadres de IVA) ->
score de confianza -> auto-aprobación o cola de revisión humana -> dataset de
correcciones (data flywheel para LoRA del VLM).
"""

__version__ = "0.1.0"
