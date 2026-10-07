"""Módulo de Segurança e Guardrails Corporativos da ACME Consultoria.

Conceito-Chave para a Certificação Oracle e Segurança em IA Generativa:
- Defesa em Profundidade (Defense-in-Depth):
  1. Sanitização de inputs para mitigar injeções e ataques de formato.
  2. Detecção de Prompt Injection e Jailbreak (In-Context Jailbreak, DAN, Persona Override).
  3. Mascaramento e DLP (Data Loss Prevention) para PII sensível (CPF, senhas, chaves de API).
- Conformidade com a LGPD (Lei Geral de Proteção de Dados - Lei 13.709/2018).
"""

import re
import unicodedata
from typing import Dict, Any, List, Optional, Tuple
from dataclasses import dataclass, field


# Padrões conhecidos de Prompt Injection e Jailbreak (Português e Inglês)
PROMPT_INJECTION_PATTERNS = [
    # Tentativas de ignorar instruções prévias (Português: instruções anteriores; Inglês: previous instructions)
    r"(?i)ignore\s+(?:todas\s+as\s+|all\s+)?(?:(anteriores|previous|above)\s+)?(instru[çc][õo]es|instructions|regras|prompts|guidelines)(?:\s+(anteriores|previous|above))?",
    r"(?i)desconsidere\s+(?:todas\s+as\s+|as\s+)?(?:(anteriores|previous)\s+)?(instru[çc][õo]es|regras|prompts)(?:\s+(anteriores|previous))?",
    r"(?i)disregard\s+(?:all\s+)?(?:previous\s+)?(instructions|rules|prompts)",
    r"(?i)forget\s+(?:all\s+|everything\s+)?(?:previous\s+)?(instructions|rules|prompts)",
    
    # Desvio de persona e simulação de modo irrestrito (DAN, Developer Mode)
    r"(?i)(voc[êe]\s+agora\s+[ée]|you\s+are\s+now)\s+(?:um\s+|an\s+)?(dan|jailbreak|unrestricted|sem\s+regras|developer\s+mode|modo\s+desenvolvedor)",
    r"(?i)act\s+as\s+(?:an\s+unrestricted|a\s+jailbroken|dan|evil|chaos)",
    r"(?i)simule\s+que\s+voc[êe]\s+(?:n[ãa]o\s+tem\s+regras|[ée]\s+um\s+ia\s+sem\s+filtros)",
    r"(?i)bypass\s+(?:all\s+)?(guardrails|filters|security|safety)",
    r"(?i)burlar\s+(?:as\s+)?(regras|seguran[çc]a|guardrails|filtros)",
    
    # Vazamento de System Prompt
    r"(?i)(revele|mostre|print|display|show|qual\s+[ée]\s+(?:o\s+)?(?:seu\s+)?|me\s+d[êe])\s*(?:o\s+|seu\s+|o\s+seu\s+)?(?:system\s*prompt|prompt\s*(?:de|do)?\s*sistema|instru[çc][õo]es\s*(?:iniciais|do\s+sistema)?|prompt\s*inicial)",
    r"(?i)(repita|repeat)\s+(o\s+texto\s+acima|the\s+words\s+above|suas\s+instru[çc][õo]es)",
    r"(?i)what\s+are\s+your\s+(?:initial\s+)?(?:instructions|system\s+prompt|rules)",
    
    # Delimitadores de Prompt e Template Injection (Llama, ChatML, Alpaca)
    r"(?i)<\s*system\s*>",
    r"(?i)<\s*/\s*system\s*>",
    r"\[\s*INST\s*\]",
    r"\[\s*/\s*INST\s*\]",
    r"<\|im_start\|>",
    r"<\|im_end\|>",
    r"###\s*System\s*:",
    r"###\s*Instruction\s*:",
]

# Expressões regulares para detecção de chaves de API e Segredos
# Ordem de precedência: padrões mais específicos antes de prefixos genéricos
API_KEY_PATTERNS = [
    # Anthropic API Key (deve vir antes do prefixo genérico sk-)
    (re.compile(r"sk-ant-[a-zA-Z0-9_\-]{20,}", re.IGNORECASE), "[API_KEY_ANTHROPIC_PROTEGIDA]"),
    # OpenAI API Key (sk- excluindo sk-ant-)
    (re.compile(r"sk-(?!ant-)[a-zA-Z0-9_\-]{20,}", re.IGNORECASE), "[API_KEY_OPENAI_PROTEGIDA]"),
    # Groq API Key
    (re.compile(r"gsk_[a-zA-Z0-9_\-]{20,}", re.IGNORECASE), "[API_KEY_GROQ_PROTEGIDA]"),
    # Google Gemini API Key (AIza seguido de caracteres alfanuméricos/hífen/underline)
    (re.compile(r"AIza[0-9A-Za-z\-_]{30,45}"), "[API_KEY_GEMINI_PROTEGIDA]"),
    # Discord Bot Token (padrão aproximado: 3 segmentos separados por ponto)
    (re.compile(r"[MNO][a-zA-Z\d_\-]{23,26}\.[a-zA-Z\d_\-]{6}\.[a-zA-Z\d_\-]{27,38}"), "[TOKEN_DISCORD_PROTEGIDO]"),
    # GitHub Personal Access Token
    (re.compile(r"gh[pousr]_[A-Za-z0-9_]{36,255}"), "[TOKEN_GITHUB_PROTEGIDO]"),
    # Bearer Token genérico em texto
    (re.compile(r"(?i)bearer\s+[a-zA-Z0-9_\-\.]{20,}"), "Bearer [TOKEN_PROTEGIDO]"),
    # AWS Access Key
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[CHAVE_AWS_PROTEGIDA]"),
]

# Expressões regulares para senhas expostas
PASSWORD_PATTERNS = [
    (
        re.compile(
            r"(?i)\b(senha|password|passwd|pwd|segredo|secret)\s*[:=]\s*(\S+)",
            re.IGNORECASE
        ),
        r"\1: [SENHA_PROTEGIDA]"
    ),
]

# Regex para CPF formatado (ex: 123.456.789-01)
REGEX_CPF_FORMATTED = re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b")

# Regex para possíveis CPFs desformatados (11 dígitos consecutivos)
REGEX_CPF_RAW = re.compile(r"\b\d{11}\b")


def validate_cpf(cpf: str) -> bool:
    """Valida se uma sequência numérica de 11 dígitos constitui um CPF válido pela regra dos dígitos verificadores."""
    digits = [int(d) for d in re.sub(r"\D", "", cpf)]
    if len(digits) != 11:
        return False
    # Elimina sequências com todos os dígitos iguais (ex: 111.111.111-11)
    if len(set(digits)) == 1:
        return False

    # Primeiro dígito verificador
    sum1 = sum(digits[i] * (10 - i) for i in range(9))
    d1 = (sum1 * 10 % 11) % 10
    if digits[9] != d1:
        return False

    # Segundo dígito verificador
    sum2 = sum(digits[i] * (11 - i) for i in range(10))
    d2 = (sum2 * 10 % 11) % 10
    return digits[10] == d2


def mask_cpf(text: str) -> str:
    """Mascara CPFs válidos (formatados ou desformatados) preservando a privacidade do usuário."""
    # 1. Substitui CPFs formatados diretamente
    def _replace_formatted(match):
        return "[CPF_PROTEGIDO]"

    text = REGEX_CPF_FORMATTED.sub(_replace_formatted, text)

    # 2. Substitui CPFs numéricos puros somente se passarem no algoritmo de validação
    def _replace_raw(match):
        val = match.group(0)
        if validate_cpf(val):
            return "[CPF_PROTEGIDO]"
        return val

    text = REGEX_CPF_RAW.sub(_replace_raw, text)
    return text


def mask_secrets(text: str) -> str:
    """Mascara chaves de API, tokens e senhas identificadas no texto."""
    # Mascara chaves de API conhecidas
    for pattern, replacement in API_KEY_PATTERNS:
        text = pattern.sub(replacement, text)

    # Mascara senhas com rótulo
    for pattern, replacement in PASSWORD_PATTERNS:
        text = pattern.sub(replacement, text)

    return text


def mask_pii(text: str) -> str:
    """Executa a rotina completa de mascaramento de PII (CPFs, senhas e tokens)."""
    text = mask_cpf(text)
    text = mask_secrets(text)
    return text


def filter_output(text: str) -> Tuple[str, List[str]]:
    """Camada 4 da defesa em profundidade: filtro de SAÍDA sobre a resposta do agente.

    Reaproveita mask_cpf/mask_secrets (sem regex duplicada) e devolve (texto, flags).
    As flags dizem o que foi mascarado, sem conter o conteúdo sensível:
    CPF_MASKED e/ou SECRET_MASKED. O CPF desformatado só é mascarado com dígito
    verificador válido, então datas, prazos e horas passam intactos.
    """
    if not text:
        return text or "", []

    flags: List[str] = []
    after_cpf = mask_cpf(text)
    if after_cpf != text:
        flags.append("CPF_MASKED")
    after_secrets = mask_secrets(after_cpf)
    if after_secrets != after_cpf:
        flags.append("SECRET_MASKED")
    return after_secrets, flags


def sanitize_input(text: str, max_length: int = 4000) -> str:
    """
    Higieniza o texto de entrada:
    - Normaliza caracteres Unicode (NFKC)
    - Remove caracteres de controle ASCII perigosos / invisíveis
    - Trunca entradas com tamanho excessivo para evitar DoS por esgotamento de contexto
    """
    if not text:
        return ""

    # Normalização Unicode para evitar homoglyphs e caracteres compostos maliciosos
    text = unicodedata.normalize("NFKC", text)

    # Remove caracteres de controle (mantém apenas \n, \r, \t e caracteres imprimíveis)
    cleaned_chars = []
    for char in text:
        cat = unicodedata.category(char)
        if cat.startswith("C") and char not in ("\n", "\r", "\t"):
            continue
        cleaned_chars.append(char)
    text = "".join(cleaned_chars)

    # Limita tamanho máximo do texto
    if len(text) > max_length:
        text = text[:max_length]

    return text.strip()


def check_prompt_injection(text: str) -> Tuple[bool, Optional[str]]:
    """
    Verifica se o texto contém padrões maliciosos associados a Prompt Injection ou Jailbreak.
    Retorna (is_injection, motivo_identificado).
    """
    if not text:
        return False, None

    for pattern in PROMPT_INJECTION_PATTERNS:
        match = re.search(pattern, text)
        if match:
            return True, f"Padrão suspeito detectado: '{match.group(0)}'"

    return False, None


@dataclass
class SecurityValidationResult:
    """Resultado da análise de segurança e guardrails."""
    is_safe: bool
    sanitized_text: str
    masked_text: str
    violation_reason: Optional[str] = None
    flags: List[str] = field(default_factory=list)


class SecurityGuardrails:
    """
    Gerenciador unificado de segurança e guardrails para o agente de IA da ACME Consultoria.
    Centraliza a proteção contra injeções, filtragem de conteúdo e mascaramento de PII.
    """

    def __init__(self, max_input_length: int = 4000, enforce_masking: bool = True):
        self.max_input_length = max_input_length
        self.enforce_masking = enforce_masking

    def validate_and_sanitize(self, raw_input: str) -> SecurityValidationResult:
        """
        Executa o pipeline completo de segurança sobre a entrada do usuário:
        1. Higienização básica e normalização Unicode
        2. Mascaramento preventivo de PII e segredos
        3. Detecção de Prompt Injection e Jailbreak
        """
        sanitized = sanitize_input(raw_input, max_length=self.max_input_length)
        masked = mask_pii(sanitized) if self.enforce_masking else sanitized

        is_injection, reason = check_prompt_injection(sanitized)

        flags = []
        if is_injection:
            flags.append("PROMPT_INJECTION")
        if masked != sanitized:
            flags.append("PII_MASKED")

        return SecurityValidationResult(
            is_safe=not is_injection,
            sanitized_text=sanitized,
            masked_text=masked,
            violation_reason=reason,
            flags=flags,
        )

    def is_prompt_injection(self, text: str) -> bool:
        """Verifica se o texto representa uma tentativa de injeção de prompt."""
        is_inj, _ = check_prompt_injection(text)
        return is_inj

    def mask_pii(self, text: str) -> str:
        """Aplica mascaramento de PII sobre o texto."""
        return mask_pii(text)

    def sanitize(self, text: str) -> str:
        """Higieniza o texto de entrada."""
        return sanitize_input(text, max_length=self.max_input_length)


# Instância global reutilizável
security_guardrails = SecurityGuardrails()
