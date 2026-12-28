"""Le modèle de langage, choisi par la configuration : « fournisseur:modèle »."""

from __future__ import annotations

import os

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel

from sre_agent.config import PROVIDERS, Config, provider_of


class ModelSetupError(RuntimeError):
    """Le modèle configuré ne peut pas être préparé ; le message dit quoi faire."""


def load_model(config: Config) -> BaseChatModel:
    """Construit le modèle de chat du fournisseur configuré. N'affiche jamais la clé."""
    name = provider_of(config.agent.model)
    provider = PROVIDERS.get(name)
    if provider and provider.key_env and not os.environ.get(provider.key_env):
        raise ModelSetupError(
            f"la clé du fournisseur {name} manque : définir {provider.key_env} dans .env ou dans l'environnement"
        )
    try:
        return init_chat_model(config.agent.model)
    except ImportError:
        extra = provider.package if provider else name
        raise ModelSetupError(
            f"le paquet du fournisseur {name} n'est pas installé : pip install sre-agent[{extra}]"
        ) from None
