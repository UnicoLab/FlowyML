"""ZenML Bridge - Seamless integration with ZenML ecosystem.

This module provides automatic discovery and wrapping of ZenML components,
making it trivial to use any ZenML integration within FlowyML.

Usage:
    # One-liner to import all ZenML components
    from flowyml.stacks.zenml_bridge import ZenMLBridge

    bridge = ZenMLBridge()
    bridge.import_all()  # Discovers and registers all ZenML flavors

    # Or import specific integration
    bridge.import_integration("mlflow")
    bridge.import_integration("kubernetes")

    # Use directly with load_component
    from flowyml.stacks.plugins import load_component
    load_component("zenml:zenml.integrations.mlflow.experiment_trackers.MLFlowExperimentTracker")
"""

import importlib
import subprocess
import sys
import logging
from dataclasses import dataclass, field
from typing import Any
from enum import Enum

from flowyml.stacks.components import (
    StackComponent,
    Orchestrator,
    ArtifactStore,
    ContainerRegistry,
    ComponentType,
)

logger = logging.getLogger(__name__)


class ZenMLComponentType(Enum):
    """ZenML component types that can be bridged."""

    ORCHESTRATOR = "orchestrator"
    ARTIFACT_STORE = "artifact_store"
    CONTAINER_REGISTRY = "container_registry"
    EXPERIMENT_TRACKER = "experiment_tracker"
    MODEL_DEPLOYER = "model_deployer"
    STEP_OPERATOR = "step_operator"
    ALERTER = "alerter"
    ANNOTATOR = "annotator"
    DATA_VALIDATOR = "data_validator"
    FEATURE_STORE = "feature_store"
    MODEL_REGISTRY = "model_registry"
    IMAGE_BUILDER = "image_builder"


@dataclass
class ZenMLFlavorInfo:
    """Information about a ZenML flavor."""

    name: str
    integration: str
    component_type: ZenMLComponentType
    flavor_class: str
    config_class: str
    implementation_class: str
    is_available: bool = False
    missing_dependencies: list[str] = field(default_factory=list)


@dataclass
class ZenMLIntegrationInfo:
    """Information about a ZenML integration."""

    name: str
    requirements: list[str]
    is_installed: bool = False
    flavors: list[ZenMLFlavorInfo] = field(default_factory=list)


# Mapping from ZenML component types to FlowyML component types
ZENML_TO_FLOWYML_TYPE: dict[ZenMLComponentType, ComponentType] = {
    ZenMLComponentType.ORCHESTRATOR: ComponentType.ORCHESTRATOR,
    ZenMLComponentType.ARTIFACT_STORE: ComponentType.ARTIFACT_STORE,
    ZenMLComponentType.CONTAINER_REGISTRY: ComponentType.CONTAINER_REGISTRY,
    # For types that don't have a direct FlowyML equivalent, we use EXECUTOR as a catch-all
    ZenMLComponentType.EXPERIMENT_TRACKER: ComponentType.EXECUTOR,
    ZenMLComponentType.MODEL_DEPLOYER: ComponentType.EXECUTOR,
    ZenMLComponentType.STEP_OPERATOR: ComponentType.EXECUTOR,
}


class ZenMLBridge:
    """Bridge for seamless ZenML integration.

    This bridge automatically discovers and wraps ZenML components,
    making them available as FlowyML stack components.

    Features:
    - Auto-discovery of installed ZenML integrations
    - One-command import of all available flavors
    - Automatic dependency checking and installation
    - Smart method mapping between ZenML and FlowyML interfaces
    """

    def __init__(self, auto_discover: bool = True):
        """Initialize the ZenML bridge.

        Args:
            auto_discover: If True, automatically discover installed integrations.
        """
        self._zenml_available = self._check_zenml_available()
        self._integrations: dict[str, ZenMLIntegrationInfo] = {}
        self._flavors: dict[str, ZenMLFlavorInfo] = {}
        self._wrapped_components: dict[str, type[StackComponent]] = {}

        if auto_discover and self._zenml_available:
            self._discover_integrations()

    def _check_zenml_available(self) -> bool:
        """Check if ZenML is installed."""
        try:
            importlib.import_module("zenml")
            return True
        except ImportError:
            return False

    def is_available(self) -> bool:
        """Check if ZenML is available."""
        return self._zenml_available

    def _discover_integrations(self) -> None:
        """Discover all available ZenML integrations and their flavors."""
        if not self._zenml_available:
            return

        try:
            from zenml.integrations.registry import integration_registry

            for integration_name, integration_class in integration_registry.integrations.items():
                try:
                    # Get integration info
                    requirements = getattr(integration_class, "REQUIREMENTS", [])
                    is_installed = integration_class.check_installation()

                    info = ZenMLIntegrationInfo(
                        name=integration_name,
                        requirements=requirements,
                        is_installed=is_installed,
                    )

                    # Get flavors if installed
                    if is_installed:
                        flavors = self._get_integration_flavors(integration_name, integration_class)
                        info.flavors = flavors
                        for flavor in flavors:
                            self._flavors[f"{integration_name}.{flavor.name}"] = flavor

                    self._integrations[integration_name] = info

                except Exception as e:
                    logger.debug(f"Could not inspect integration {integration_name}: {e}")

        except ImportError as e:
            logger.warning(f"Could not import ZenML integration registry: {e}")

    def _get_integration_flavors(
        self,
        integration_name: str,
        integration_class: Any,
    ) -> list[ZenMLFlavorInfo]:
        """Get all flavors provided by an integration."""
        flavors = []

        try:
            # ZenML integrations expose flavors via FLAVOR_CLASSES
            flavor_classes = getattr(integration_class, "FLAVOR_CLASSES", {})

            for component_type_str, flavor_class in flavor_classes.items():
                try:
                    # Map string type to enum
                    component_type = ZenMLComponentType(component_type_str)

                    # Get flavor metadata
                    flavor_name = getattr(flavor_class, "name", flavor_class.__name__)
                    config_class = getattr(flavor_class, "config_class", "")
                    impl_class = getattr(flavor_class, "implementation_class", "")

                    flavor_info = ZenMLFlavorInfo(
                        name=flavor_name,
                        integration=integration_name,
                        component_type=component_type,
                        flavor_class=f"{flavor_class.__module__}.{flavor_class.__name__}",
                        config_class=str(config_class),
                        implementation_class=str(impl_class),
                        is_available=True,
                    )
                    flavors.append(flavor_info)

                except (ValueError, AttributeError) as e:
                    logger.debug(f"Could not process flavor {flavor_class}: {e}")

        except Exception as e:
            logger.debug(f"Could not get flavors for {integration_name}: {e}")

        return flavors

    def list_integrations(self) -> list[ZenMLIntegrationInfo]:
        """List all discovered ZenML integrations."""
        return list(self._integrations.values())

    def list_installed_integrations(self) -> list[str]:
        """List names of installed ZenML integrations."""
        return [name for name, info in self._integrations.items() if info.is_installed]

    def list_available_integrations(self) -> list[str]:
        """List names of all available (but not necessarily installed) integrations."""
        return list(self._integrations.keys())

    def list_flavors(self, integration: str | None = None) -> list[ZenMLFlavorInfo]:
        """List all discovered flavors, optionally filtered by integration."""
        if integration:
            return [f for f in self._flavors.values() if f.integration == integration]
        return list(self._flavors.values())

    def install_integration(self, integration_name: str) -> bool:
        """Install a ZenML integration and its dependencies.

        This will automatically install ZenML if it's not already present,
        then install the requested integration.

        Args:
            integration_name: Name of the integration (e.g., "mlflow", "kubernetes")

        Returns:
            True if installation was successful.
        """
        # Step 1: Ensure ZenML is installed
        if not self._zenml_available:
            logger.info("ZenML not found. Installing ZenML first...")
            if not self._install_zenml():
                logger.error("Failed to install ZenML. Cannot proceed with integration installation.")
                return False
            # Update availability flag
            self._zenml_available = True
            logger.info("ZenML installed successfully.")

        # Step 2: Install the integration
        try:
            logger.info(f"Installing ZenML integration: {integration_name}...")
            result = subprocess.run(
                [sys.executable, "-m", "zenml", "integration", "install", integration_name, "-y"],
                capture_output=True,
                text=True,
            )

            if result.returncode == 0:
                # Refresh discovery
                importlib.invalidate_caches()
                self._discover_integrations()
                logger.info(f"Successfully installed ZenML integration: {integration_name}")
                return True
            else:
                logger.error(f"Failed to install {integration_name}: {result.stderr}")
                return False

        except Exception as e:
            logger.error(f"Error installing integration {integration_name}: {e}")
            return False

    def _install_zenml(self) -> bool:
        """Install ZenML package.

        Returns:
            True if installation was successful.
        """
        try:
            logger.info("Installing ZenML...")
            result = subprocess.run(
                [sys.executable, "-m", "pip", "install", "zenml"],
                capture_output=True,
                text=True,
            )

            if result.returncode == 0:
                # Invalidate import caches and re-check
                importlib.invalidate_caches()
                return True
            else:
                logger.error(f"Failed to install ZenML: {result.stderr}")
                return False

        except Exception as e:
            logger.error(f"Error installing ZenML: {e}")
            return False

    def import_integration(self, integration_name: str) -> list[type[StackComponent]]:
        """Import all components from a ZenML integration.

        Args:
            integration_name: Name of the integration to import.

        Returns:
            List of wrapped FlowyML component classes.
        """
        components = []

        integration = self._integrations.get(integration_name)
        if not integration:
            logger.warning(f"Integration '{integration_name}' not found. Run discover() first.")
            return components

        if not integration.is_installed:
            logger.warning(
                f"Integration '{integration_name}' is not installed. "
                f"Run install_integration('{integration_name}') first.",
            )
            return components

        for flavor in integration.flavors:
            try:
                wrapped = self.wrap_flavor(flavor)
                if wrapped:
                    components.append(wrapped)
            except Exception as e:
                logger.warning(f"Could not wrap flavor {flavor.name}: {e}")

        return components

    def import_all(self) -> dict[str, list[type[StackComponent]]]:
        """Import all components from all installed ZenML integrations.

        Returns:
            Dictionary mapping integration names to lists of wrapped components.
        """
        result = {}

        for integration_name in self.list_installed_integrations():
            components = self.import_integration(integration_name)
            if components:
                result[integration_name] = components

        return result

    def wrap_flavor(self, flavor: ZenMLFlavorInfo) -> type[StackComponent] | None:
        """Wrap a ZenML flavor as a FlowyML component.

        Args:
            flavor: The flavor info to wrap.

        Returns:
            A FlowyML StackComponent class that wraps the ZenML component.
        """
        cache_key = f"{flavor.integration}.{flavor.name}"

        # Return cached wrapper if available
        if cache_key in self._wrapped_components:
            return self._wrapped_components[cache_key]

        # Determine target type
        target_type = ZENML_TO_FLOWYML_TYPE.get(
            flavor.component_type,
            ComponentType.EXECUTOR,
        )

        # Create appropriate wrapper based on component type
        if target_type == ComponentType.ORCHESTRATOR:
            wrapper = self._create_orchestrator_wrapper(flavor)
        elif target_type == ComponentType.ARTIFACT_STORE:
            wrapper = self._create_artifact_store_wrapper(flavor)
        elif target_type == ComponentType.CONTAINER_REGISTRY:
            wrapper = self._create_container_registry_wrapper(flavor)
        else:
            wrapper = self._create_generic_wrapper(flavor, target_type)

        if wrapper:
            self._wrapped_components[cache_key] = wrapper

        return wrapper

    def wrap_component(
        self,
        component_class: Any,
        name: str,
        config: dict[str, Any] | None = None,
    ) -> type[StackComponent]:
        """Wrap an external ZenML component class into a FlowyML component.

        This method is called by the ComponentRegistry when using the 'zenml:' prefix.

        Args:
            component_class: The ZenML component class to wrap.
            name: Name for the wrapped component.
            config: Optional configuration dictionary.

        Returns:
            A FlowyML StackComponent class.
        """
        # Infer component type from class name or hierarchy
        target_type = self._infer_component_type(component_class)

        if target_type == ComponentType.ORCHESTRATOR:
            return self._create_orchestrator_wrapper_from_class(component_class, name)
        elif target_type == ComponentType.ARTIFACT_STORE:
            return self._create_artifact_store_wrapper_from_class(component_class, name)
        elif target_type == ComponentType.CONTAINER_REGISTRY:
            return self._create_container_registry_wrapper_from_class(component_class, name)
        else:
            return self._create_generic_wrapper_from_class(component_class, name, target_type)

    def _infer_component_type(self, component_class: Any) -> ComponentType:
        """Infer FlowyML component type from ZenML class."""
        class_name = component_class.__name__.lower()
        module_name = component_class.__module__.lower()

        if "orchestrator" in class_name or "orchestrator" in module_name:
            return ComponentType.ORCHESTRATOR
        elif "artifact" in class_name and "store" in class_name:
            return ComponentType.ARTIFACT_STORE
        elif "container" in class_name and "registry" in class_name:
            return ComponentType.CONTAINER_REGISTRY
        else:
            return ComponentType.EXECUTOR

    def _create_orchestrator_wrapper(self, flavor: ZenMLFlavorInfo) -> type[Orchestrator] | None:
        """Create an Orchestrator wrapper from a ZenML flavor."""
        try:
            # Import the implementation class
            module_path, class_name = flavor.implementation_class.rsplit(".", 1)
            module = importlib.import_module(module_path)
            zenml_class = getattr(module, class_name)

            return self._create_orchestrator_wrapper_from_class(zenml_class, flavor.name)

        except Exception as e:
            logger.warning(f"Could not create orchestrator wrapper for {flavor.name}: {e}")
            return None

    def _create_orchestrator_wrapper_from_class(
        self,
        zenml_class: Any,
        name: str,
    ) -> type[Orchestrator]:
        """Create an Orchestrator wrapper from a ZenML class."""

        class ZenMLOrchestratorWrapper(Orchestrator):
            """Wrapped ZenML Orchestrator."""

            _zenml_class = zenml_class
            _flavor_name = name

            def __init__(self, **kwargs):
                super().__init__(name)
                self._zenml_instance = self._zenml_class(**kwargs)

            @property
            def component_type(self) -> ComponentType:
                return ComponentType.ORCHESTRATOR

            def validate(self) -> bool:
                if hasattr(self._zenml_instance, "validate"):
                    return self._zenml_instance.validate()
                return True

            def to_dict(self) -> dict[str, Any]:
                if hasattr(self._zenml_instance, "dict"):
                    return self._zenml_instance.dict()
                if hasattr(self._zenml_instance, "model_dump"):
                    return self._zenml_instance.model_dump()
                return {"name": self.name, "type": "zenml_orchestrator"}

            def run_pipeline(
                self,
                pipeline: Any,
                run_id: str,
                resources: Any = None,
                docker_config: Any = None,
                inputs: dict[str, Any] | None = None,
                context: dict[str, Any] | None = None,
                **kwargs,
            ) -> Any:
                """Run pipeline via ZenML orchestrator."""
                # Try various method names that ZenML orchestrators might use
                for method_name in ["run", "run_pipeline", "prepare_or_run_pipeline"]:
                    if hasattr(self._zenml_instance, method_name):
                        method = getattr(self._zenml_instance, method_name)
                        return method(pipeline, **kwargs)

                logger.warning(f"ZenML orchestrator {self.name} has no run method")
                return None

            def get_run_status(self, run_id: str) -> str:
                if hasattr(self._zenml_instance, "get_run_status"):
                    return self._zenml_instance.get_run_status(run_id)
                if hasattr(self._zenml_instance, "get_pipeline_run_status"):
                    return self._zenml_instance.get_pipeline_run_status(run_id)
                return "unknown"

            def __getattr__(self, attr: str) -> Any:
                """Delegate unknown attributes to ZenML instance."""
                return getattr(self._zenml_instance, attr)

        ZenMLOrchestratorWrapper.__name__ = f"ZenML{zenml_class.__name__}Wrapper"
        ZenMLOrchestratorWrapper.__doc__ = f"FlowyML wrapper for ZenML {name} orchestrator."

        return ZenMLOrchestratorWrapper

    def _create_artifact_store_wrapper(self, flavor: ZenMLFlavorInfo) -> type[ArtifactStore] | None:
        """Create an ArtifactStore wrapper from a ZenML flavor."""
        try:
            module_path, class_name = flavor.implementation_class.rsplit(".", 1)
            module = importlib.import_module(module_path)
            zenml_class = getattr(module, class_name)

            return self._create_artifact_store_wrapper_from_class(zenml_class, flavor.name)

        except Exception as e:
            logger.warning(f"Could not create artifact store wrapper for {flavor.name}: {e}")
            return None

    def _create_artifact_store_wrapper_from_class(
        self,
        zenml_class: Any,
        name: str,
    ) -> type[ArtifactStore]:
        """Create an ArtifactStore wrapper from a ZenML class."""

        class ZenMLArtifactStoreWrapper(ArtifactStore):
            """Wrapped ZenML Artifact Store."""

            _zenml_class = zenml_class
            _flavor_name = name

            def __init__(self, **kwargs):
                super().__init__(name)
                self._zenml_instance = self._zenml_class(**kwargs)

            @property
            def component_type(self) -> ComponentType:
                return ComponentType.ARTIFACT_STORE

            def validate(self) -> bool:
                if hasattr(self._zenml_instance, "validate"):
                    return self._zenml_instance.validate()
                return True

            def to_dict(self) -> dict[str, Any]:
                if hasattr(self._zenml_instance, "dict"):
                    return self._zenml_instance.dict()
                if hasattr(self._zenml_instance, "model_dump"):
                    return self._zenml_instance.model_dump()
                return {"name": self.name, "type": "zenml_artifact_store"}

            def save(self, artifact: Any, path: str) -> str:
                # ZenML uses copyfile/open for artifact operations
                if hasattr(self._zenml_instance, "copyfile"):
                    return self._zenml_instance.copyfile(artifact, path)
                if hasattr(self._zenml_instance, "save"):
                    return self._zenml_instance.save(artifact, path)
                raise NotImplementedError(f"ZenML {name} does not support save operation")

            def load(self, path: str) -> Any:
                if hasattr(self._zenml_instance, "open"):
                    return self._zenml_instance.open(path)
                if hasattr(self._zenml_instance, "load"):
                    return self._zenml_instance.load(path)
                raise NotImplementedError(f"ZenML {name} does not support load operation")

            def exists(self, path: str) -> bool:
                if hasattr(self._zenml_instance, "exists"):
                    return self._zenml_instance.exists(path)
                if hasattr(self._zenml_instance, "isfile"):
                    return self._zenml_instance.isfile(path)
                return False

            def __getattr__(self, attr: str) -> Any:
                return getattr(self._zenml_instance, attr)

        ZenMLArtifactStoreWrapper.__name__ = f"ZenML{zenml_class.__name__}Wrapper"
        return ZenMLArtifactStoreWrapper

    def _create_container_registry_wrapper(
        self,
        flavor: ZenMLFlavorInfo,
    ) -> type[ContainerRegistry] | None:
        """Create a ContainerRegistry wrapper from a ZenML flavor."""
        try:
            module_path, class_name = flavor.implementation_class.rsplit(".", 1)
            module = importlib.import_module(module_path)
            zenml_class = getattr(module, class_name)

            return self._create_container_registry_wrapper_from_class(zenml_class, flavor.name)

        except Exception as e:
            logger.warning(f"Could not create container registry wrapper for {flavor.name}: {e}")
            return None

    def _create_container_registry_wrapper_from_class(
        self,
        zenml_class: Any,
        name: str,
    ) -> type[ContainerRegistry]:
        """Create a ContainerRegistry wrapper from a ZenML class."""

        class ZenMLContainerRegistryWrapper(ContainerRegistry):
            """Wrapped ZenML Container Registry."""

            _zenml_class = zenml_class
            _flavor_name = name

            def __init__(self, **kwargs):
                super().__init__(name)
                self._zenml_instance = self._zenml_class(**kwargs)

            @property
            def component_type(self) -> ComponentType:
                return ComponentType.CONTAINER_REGISTRY

            def validate(self) -> bool:
                if hasattr(self._zenml_instance, "validate"):
                    return self._zenml_instance.validate()
                return True

            def to_dict(self) -> dict[str, Any]:
                if hasattr(self._zenml_instance, "dict"):
                    return self._zenml_instance.dict()
                if hasattr(self._zenml_instance, "model_dump"):
                    return self._zenml_instance.model_dump()
                return {"name": self.name, "type": "zenml_container_registry"}

            def push_image(self, image_name: str, tag: str = "latest") -> str:
                if hasattr(self._zenml_instance, "push_image"):
                    return self._zenml_instance.push_image(image_name, tag)
                if hasattr(self._zenml_instance, "prepare_image_push"):
                    return self._zenml_instance.prepare_image_push(image_name, tag)
                raise NotImplementedError(f"ZenML {name} does not support push_image")

            def pull_image(self, image_name: str, tag: str = "latest") -> None:
                if hasattr(self._zenml_instance, "pull_image"):
                    return self._zenml_instance.pull_image(image_name, tag)
                return None

            def get_image_uri(self, image_name: str, tag: str = "latest") -> str:
                if hasattr(self._zenml_instance, "get_image_uri"):
                    return self._zenml_instance.get_image_uri(image_name, tag)
                # Fallback: construct URI from registry URI
                if hasattr(self._zenml_instance, "uri"):
                    return f"{self._zenml_instance.uri}/{image_name}:{tag}"
                return f"{image_name}:{tag}"

            def __getattr__(self, attr: str) -> Any:
                return getattr(self._zenml_instance, attr)

        ZenMLContainerRegistryWrapper.__name__ = f"ZenML{zenml_class.__name__}Wrapper"
        return ZenMLContainerRegistryWrapper

    def _create_generic_wrapper(
        self,
        flavor: ZenMLFlavorInfo,
        target_type: ComponentType,
    ) -> type[StackComponent] | None:
        """Create a generic wrapper for other ZenML component types."""
        try:
            module_path, class_name = flavor.implementation_class.rsplit(".", 1)
            module = importlib.import_module(module_path)
            zenml_class = getattr(module, class_name)

            return self._create_generic_wrapper_from_class(zenml_class, flavor.name, target_type)

        except Exception as e:
            logger.warning(f"Could not create wrapper for {flavor.name}: {e}")
            return None

    def _create_generic_wrapper_from_class(
        self,
        zenml_class: Any,
        name: str,
        target_type: ComponentType,
    ) -> type[StackComponent]:
        """Create a generic wrapper from a ZenML class."""

        class ZenMLGenericWrapper(StackComponent):
            """Wrapped ZenML Component."""

            _zenml_class = zenml_class
            _flavor_name = name
            _target_type = target_type

            def __init__(self, **kwargs):
                super().__init__(name)
                self._zenml_instance = self._zenml_class(**kwargs)

            @property
            def component_type(self) -> ComponentType:
                return self._target_type

            def validate(self) -> bool:
                if hasattr(self._zenml_instance, "validate"):
                    return self._zenml_instance.validate()
                return True

            def to_dict(self) -> dict[str, Any]:
                if hasattr(self._zenml_instance, "dict"):
                    return self._zenml_instance.dict()
                if hasattr(self._zenml_instance, "model_dump"):
                    return self._zenml_instance.model_dump()
                return {"name": self.name, "type": f"zenml_{name}"}

            def __getattr__(self, attr: str) -> Any:
                return getattr(self._zenml_instance, attr)

        ZenMLGenericWrapper.__name__ = f"ZenML{zenml_class.__name__}Wrapper"
        return ZenMLGenericWrapper


# Convenience functions for easy access
def get_zenml_bridge() -> ZenMLBridge:
    """Get a ZenML bridge instance."""
    return ZenMLBridge()


def list_zenml_integrations() -> list[str]:
    """List all available ZenML integrations."""
    bridge = ZenMLBridge()
    return bridge.list_available_integrations()


def list_installed_zenml_integrations() -> list[str]:
    """List installed ZenML integrations."""
    bridge = ZenMLBridge()
    return bridge.list_installed_integrations()


def install_zenml_integration(name: str) -> bool:
    """Install a ZenML integration."""
    bridge = ZenMLBridge()
    return bridge.install_integration(name)


def import_zenml_integration(name: str) -> list[type[StackComponent]]:
    """Import all components from a ZenML integration."""
    bridge = ZenMLBridge()
    return bridge.import_integration(name)


def import_all_zenml() -> dict[str, list[type[StackComponent]]]:
    """Import all components from all installed ZenML integrations."""
    bridge = ZenMLBridge()
    return bridge.import_all()
