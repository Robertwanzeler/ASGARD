#!/usr/bin/env python3
"""
GreenRAN O-RAN - rApp xApp Manager
===================================

Responsabilidade: Controla o ciclo de vida dos xApps
- Iniciar/Parar processos de xApps
- Verificar status de execução
- Garantir fallback do Slicer se rApp parar

Arquitetura:
    rApp → XAppManager → xApp_Slicer (sempre ativo)
                       → xApp_Energy (controlado pelo rApp)

Uso:
    from rapp_xapp_manager import XAppManager
    
    xm = XAppManager()
    xm.start("slicer")           # Inicia Slicer (prioridade)
    xm.start("energy_saver")      # Inicia Energy se permitido
    xm.stop("energy_saver")       # Para Energy se necessário
    xm.is_running("slicer")        # Verifica status
"""

import os
import sys
import signal
import subprocess
import time
from datetime import datetime
from pathlib import Path
from greenran_paths import (
    PROJECT_ROOT,
    FLEXRIC_DIR,
    FLEXRIC_LIB_DIR,
    FLEXRIC_BUILD_DIR,
    XAPP_SLICER_LOG_PATH,
    XAPP_ENERGY_LOG_PATH,
    XAPP_VEHICLE_LOG_PATH,
    XAPP_TASAM_LOG_PATH,
    XAPP_SLICER_PID_PATH,
    XAPP_ENERGY_PID_PATH,
    XAPP_VEHICLE_PID_PATH,
    XAPP_TASAM_PID_PATH,
    STATE_DIR,
    XAPP_SOCKET_DIR,
    SLICER_SOCKET_PATH,
    ENERGY_SOCKET_PATH,
    TASAM_CONTROL_SOCKET_PATH,
    VEHICLE_INTENT_PATH,
    VEHICLE_SAFETY_STATUS_PATH,
    EXTENDED_METRICS_JSON_PATH,
    get_fixed_service_imsis,
    as_str,
    ensure_runtime_dirs,
)
from greenran_infra_budget import CgroupV2Controller, InfraBudgetError

BASE_DIR = as_str(PROJECT_ROOT)
FLEXRIC_DIR = as_str(FLEXRIC_DIR)
FLEXRIC_LIB = as_str(FLEXRIC_LIB_DIR)
FLEXRIC_BUILD = as_str(FLEXRIC_BUILD_DIR)

XAPP_PATHS = {
    "slicer": f"{FLEXRIC_BUILD}/examples/xApp/c/xapp_slicer",
    "energy_saver": f"{FLEXRIC_BUILD}/examples/xApp/c/xapp_energy_saver",
    "vehicle_control": f"{BASE_DIR}/src/xapp_vehicle_control.py",
    "tasam_actuator": f"{FLEXRIC_BUILD}/examples/xApp/c/xapp_tasam_actuator",
}

XAPP_BUILD_DIR_CANDIDATES = [
    Path(FLEXRIC_BUILD),
    Path(FLEXRIC_DIR) / "build",
]

XAPP_LOG_PATHS = {
    "slicer": as_str(XAPP_SLICER_LOG_PATH),
    "energy_saver": as_str(XAPP_ENERGY_LOG_PATH),
    "vehicle_control": as_str(XAPP_VEHICLE_LOG_PATH),
    "tasam_actuator": as_str(XAPP_TASAM_LOG_PATH),
}

XAPP_PID_PATHS = {
    "slicer": as_str(XAPP_SLICER_PID_PATH),
    "energy_saver": as_str(XAPP_ENERGY_PID_PATH),
    "vehicle_control": as_str(XAPP_VEHICLE_PID_PATH),
    "tasam_actuator": as_str(XAPP_TASAM_PID_PATH),
}


def build_xapp_command(xapp_name, binary_path, config_file, flexric_lib, xapp_port):
    """Build the command line for an xApp with its supported options.

    All GreenRAN xApps use the same FlexRIC argument parser, including the
    TA-SAM actuator.  Passing ``-x`` to the actuator is required for isolated
    parallel slots; otherwise it silently falls back to FlexRIC's default
    port (36422) and its transport ACK can be delivered by the wrong RIC.
    """
    command = [binary_path, "-x", str(xapp_port),
               "-c", config_file, "-p", f"{flexric_lib}/"]
    # CMF campaign 2026-11-17: the legacy build of xapp_energy_saver in
    # flexric/build_e2ap_v1 does not accept the -x (xapp port) flag.  Passing
    # it makes the process exit immediately with "invalid option -- 'x'",
    # so the energy controller never applies any power reduction.  The
    # energy saver uses FlexRIC's default port; with a single RIC per run
    # there is no cross-talk.  All other xApps keep -x for isolated slots.
    # CMF 2026-11-18 E2SM-RC fix: -x deve vir ANTES de -c/-p; o FlexRIC
    # reaplica os defaults ao carregar o arquivo de config e sobrescreve
    # xapp_port se -x aparecer depois (observado: PORT voltava a 36422).
    # A porta é passada a TODOS os xApps, inclusive energy_saver.
    return command


class XAppManager:
    """
    Gerenciador de ciclo de vida dos xApps.
    
    Funcionalidades:
    - Iniciar xApp como subprocesso
    - Parar xApp via signals
    - Verificar se xApp está rodando
    - Fallback: Slicer continua se rApp morrer
    """
    
    def __init__(self, base_dir=BASE_DIR):
        """
        Inicializa o XAppManager.
        
        Args:
            base_dir: Diretório base do projeto
        """
        self.base_dir = base_dir
        self.flexric_dir = f"{base_dir}/flexric"
        self.flexric_lib = f"{base_dir}/flexric_lib"
        self.flexric_build = f"{self.flexric_dir}/build_e2ap_v1"
        
        self.processes = {}
        self.unavailable_xapps = set()
        self.ld_library_path = f"{self.flexric_build}/src/ric:{self.flexric_lib}:{self.flexric_build}/src/xApp"
        
        self.config_file = f"{base_dir}/flexric/flexric.conf"
        
        ensure_runtime_dirs()
        
        print("[XAppManager] Inicializado")
    
    def _get_env(self):
        """Retorna environment com LD_LIBRARY_PATH configurado."""
        env = os.environ.copy()
        env['LD_LIBRARY_PATH'] = self.ld_library_path
        env['GREENRAN_SLICER_SOCKET_PATH'] = as_str(SLICER_SOCKET_PATH)
        env['GREENRAN_ENERGY_SOCKET_PATH'] = as_str(ENERGY_SOCKET_PATH)
        env['GREENRAN_TASAM_CONTROL_SOCKET_PATH'] = as_str(TASAM_CONTROL_SOCKET_PATH)
        return env

    def _candidate_binary_paths(self, xapp_name):
        if xapp_name == "vehicle_control":
            return [Path(XAPP_PATHS[xapp_name])]

        binary_name = Path(XAPP_PATHS[xapp_name]).name
        candidates = []
        for build_dir in XAPP_BUILD_DIR_CANDIDATES:
            candidates.extend([
                build_dir / 'examples' / 'xApp' / 'c' / binary_name,
                build_dir / 'examples' / 'xApp' / 'c' / xapp_name / binary_name,
                build_dir / 'examples' / 'xApp' / 'c' / xapp_name / binary_name,
            ])
        candidates.append(Path(XAPP_PATHS[xapp_name]))
        unique = []
        seen = set()
        for candidate in candidates:
            candidate = candidate.resolve() if candidate.is_absolute() else candidate
            key = str(candidate)
            if key not in seen:
                seen.add(key)
                unique.append(candidate)
        return unique

    def _resolve_binary_path(self, xapp_name):
        for candidate in self._candidate_binary_paths(xapp_name):
            if candidate.exists() and os.access(candidate, os.X_OK):
                return str(candidate)
        return None

    def is_available(self, xapp_name):
        if xapp_name in self.unavailable_xapps:
            return False
        return self._resolve_binary_path(xapp_name) is not None

    def _vehicle_safety_c_command(self):
        """Comando do xApp-VehicleSafety nativo (Fase 1), atrás de flag.

        ``GREENRAN_VEHICLE_XAPP=c`` seleciona o binário C; qualquer problema
        (flag ausente/valor diferente, binário não construído) devolve None e
        o chamador usa o framework Python como fallback, com aviso explícito
        quando a flag pedia o modo C.
        """
        mode = os.environ.get("GREENRAN_VEHICLE_XAPP", "python").strip().lower()
        if mode != "c":
            return None
        candidate = (
            Path(self.flexric_build)
            / "examples"
            / "xApp"
            / "c"
            / "xapp_vehicle_control"
        )
        if not (candidate.exists() and os.access(candidate, os.X_OK)):
            print(
                "[XAppManager] AVISO: GREENRAN_VEHICLE_XAPP=c mas binário "
                "xapp_vehicle_control ausente; usando fallback Python"
            )
            return None
        vehicle_imsis = ",".join(
            str(value) for value in get_fixed_service_imsis()["vehicle"]
        )
        command = [
            str(candidate),
            "--metrics-path",
            as_str(EXTENDED_METRICS_JSON_PATH),
            "--intent-path",
            as_str(VEHICLE_INTENT_PATH),
            "--status-path",
            as_str(VEHICLE_SAFETY_STATUS_PATH),
            "--vehicle-imsis",
            vehicle_imsis,
            "--interval",
            "2",
        ]
        command.extend(
            [
                "-c",
                self.config_file,
                "-p",
                f"{self.flexric_lib}/",
                "-x",
                str(os.environ.get("GREENRAN_E2_XAPP_PORT", "36422")),
            ]
        )
        return command
    
    def start(self, xapp_name):
        """
        Inicia um xApp.
        
        Args:
            xapp_name: 'slicer' ou 'energy_saver'
        
        Returns:
            bool: True se iniciou com sucesso
        """
        if xapp_name not in XAPP_PATHS:
            print(f"[XAppManager] ERRO: xApp desconhecido '{xapp_name}'")
            return False
        
        if xapp_name in self.unavailable_xapps:
            return False

        if self.is_running(xapp_name):
            print(f"[XAppManager] {xapp_name} já está rodando (PID: {self.get_pid(xapp_name)})")
            return True
        
        binary_path = self._resolve_binary_path(xapp_name)
        log_path = XAPP_LOG_PATHS[xapp_name]
        pid_path = XAPP_PID_PATHS[xapp_name]
        
        if not binary_path:
            self.unavailable_xapps.add(xapp_name)
            tried = ', '.join(str(p) for p in self._candidate_binary_paths(xapp_name))
            print(f"[XAppManager] AVISO: xApp '{xapp_name}' indisponível neste build; candidatos verificados: {tried}")
            return False
        
        try:
            if xapp_name == "vehicle_control":
                vehicle_c_command = self._vehicle_safety_c_command()
                if vehicle_c_command is not None:
                    command = vehicle_c_command
                    binary_path = command[0]
                else:
                    command = [sys.executable, binary_path, "--interval", "2"]
            else:
                command = build_xapp_command(
                    xapp_name,
                    binary_path,
                    self.config_file,
                    self.flexric_lib,
                    os.environ.get("GREENRAN_E2_XAPP_PORT", "36422"),
                )

            # Keep every restart in the campaign log.  Replacing the file on
            # each restart hid the first E2/RC crash and made the native
            # confirmation diagnosis impossible.
            with open(log_path, 'a', encoding='utf-8') as log_file:
                log_file.write(
                    f"[XAppManager] starting {xapp_name} binary={binary_path}\n"
                )
                log_file.flush()
                process = subprocess.Popen(
                    command,
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                    env=self._get_env(),
                    preexec_fn=os.setsid
                )
            
            self.processes[xapp_name] = process
            if (
                xapp_name == "tasam_actuator"
                and os.environ.get("GREENRAN_CGROUP_ENFORCE", "0").strip().lower()
                in {"1", "true", "yes", "on"}
            ):
                try:
                    CgroupV2Controller().attach("tasam", process.pid)
                except InfraBudgetError:
                    process.terminate()
                    process.wait(timeout=2)
                    raise
            
            with open(pid_path, 'w') as f:
                f.write(str(process.pid))
            
            print(f"[XAppManager] {xapp_name} iniciado (PID: {process.pid})")
            return True
            
        except Exception as e:
            print(f"[XAppManager] ERRO ao iniciar {xapp_name}: {e}")
            return False
    
    def stop(self, xapp_name, timeout=2):
        """
        Para um xApp.
        
        Args:
            xapp_name: 'slicer' ou 'energy_saver'
            timeout: Segundos para esperar graceful shutdown
        
        Returns:
            bool: True se parou com sucesso
        """
        if xapp_name not in XAPP_PATHS:
            print(f"[XAppManager] ERRO: xApp desconhecido '{xapp_name}'")
            return False
        
        if not self.is_running(xapp_name):
            if xapp_name == "tasam_actuator":
                self._stop_tasam_actuator_child()
            print(f"[XAppManager] {xapp_name} não está rodando")
            return True
        
        process = self.processes.get(xapp_name)
        pid = self.get_pid(xapp_name)
        
        if process is None and pid is None:
            print(f"[XAppManager] {xapp_name} não está rodando")
            return True
        
        try:
            if process:
                pgid = os.getpgid(process.pid)
                os.killpg(pgid, signal.SIGTERM)
            elif pid:
                os.killpg(os.getpgid(pid), signal.SIGTERM)
            
            time.sleep(0.2)

            if self.is_running(xapp_name):
                print(f"[XAppManager] SIGTERM não funcionou, enviando SIGKILL...")
                if process:
                    os.killpg(os.getpgid(process.pid), signal.SIGKILL)
                elif pid:
                    os.killpg(os.getpgid(pid), signal.SIGKILL)
                time.sleep(0.2)
            
            self._cleanup(xapp_name)
            print(f"[XAppManager] {xapp_name} parado")
            return True
            
        except ProcessLookupError:
            print(f"[XAppManager] {xapp_name} já estava parado")
            self._cleanup(xapp_name)
            return True
        except Exception as e:
            print(f"[XAppManager] ERRO ao parar {xapp_name}: {e}")
            return False

    def _stop_tasam_actuator_child(self):
        supervisor_pid_path = XAPP_PID_PATHS["tasam_actuator"]
        child_pid_path = Path(supervisor_pid_path).with_name(
            "xapp_tasam_actuator_child.pid"
        )
        try:
            child_pid = int(child_pid_path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            child_pid_path.unlink(missing_ok=True)
            return

        try:
            command = Path(f"/proc/{child_pid}/cmdline").read_bytes()
        except OSError:
            child_pid_path.unlink(missing_ok=True)
            return
        if b"xapp_tasam_actuator" not in command:
            child_pid_path.unlink(missing_ok=True)
            return

        try:
            os.kill(child_pid, signal.SIGTERM)
        except ProcessLookupError:
            child_pid_path.unlink(missing_ok=True)
            return
        except PermissionError as exc:
            print(f"[XAppManager] ERRO ao parar filho do TA-SAM actuator: {exc}")
            return

        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and Path(f"/proc/{child_pid}").exists():
            time.sleep(0.1)

        if Path(f"/proc/{child_pid}").exists():
            try:
                command = Path(f"/proc/{child_pid}/cmdline").read_bytes()
            except OSError:
                command = b""
            if b"xapp_tasam_actuator" in command:
                try:
                    os.kill(child_pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                except PermissionError as exc:
                    print(f"[XAppManager] ERRO ao forçar parada do TA-SAM actuator: {exc}")
                    return
        child_pid_path.unlink(missing_ok=True)
    
    def is_running(self, xapp_name):
        """
        Verifica se xApp está rodando.
        
        Args:
            xapp_name: 'slicer' ou 'energy_saver'
        
        Returns:
            bool: True se está rodando
        """
        pid = self.get_pid(xapp_name)
        
        if pid is None:
            return False
        
        # Verificar se o processo é zumbi/defunct
        try:
            with open(f'/proc/{pid}/cmdline', 'rb') as f:
                cmdline = f.read().decode(errors='ignore').replace('\x00', ' ')
            expected = {
                'slicer': 'xapp_slicer',
                'energy_saver': 'xapp_energy_saver',
                'vehicle_control': 'xapp_vehicle_control.py',
                'tasam_actuator': 'xapp_tasam_actuator',
            }.get(xapp_name, '')
            if xapp_name == "vehicle_control":
                is_python_vehicle = "xapp_vehicle_control.py" in cmdline
                is_c_vehicle = "c/xapp_vehicle_control " in cmdline
                if not (is_python_vehicle or is_c_vehicle):
                    self._cleanup(xapp_name)
                    return False
            elif expected and expected not in cmdline:
                self._cleanup(xapp_name)
                return False
        except (FileNotFoundError, PermissionError):
            self._cleanup(xapp_name)
            return False
        try:
            with open(f'/proc/{pid}/status', 'r') as f:
                status = f.read()
                # Processos zumbis têm "State: Z (zombie)"
                if 'State: Z' in status:
                    print(f"[XAppManager] {xapp_name} (PID: {pid}) é zumbi - limpando")
                    self._cleanup(xapp_name)
                    return False
        except (FileNotFoundError, PermissionError):
            pass
        
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            self._cleanup(xapp_name)
            return False
    
    def get_pid(self, xapp_name):
        """
        Obtém PID do xApp.
        
        Args:
            xapp_name: 'slicer' ou 'energy_saver'
        
        Returns:
            int: PID ou None se não está rodando
        """
        pid_path = XAPP_PID_PATHS.get(xapp_name)
        
        if pid_path and os.path.exists(pid_path):
            try:
                with open(pid_path, 'r') as f:
                    return int(f.read().strip())
            except:
                return None
        
        if xapp_name in self.processes and self.processes[xapp_name]:
            return self.processes[xapp_name].poll()
        
        return None
    
    def restart(self, xapp_name):
        """
        Reinicia um xApp.
        
        Args:
            xapp_name: 'slicer' ou 'energy_saver'
        
        Returns:
            bool: True se reiniciou com sucesso
        """
        print(f"[XAppManager] Reiniciando {xapp_name}...")
        self.stop(xapp_name)
        time.sleep(0.3)
        return self.start(xapp_name)
    
    def _cleanup(self, xapp_name):
        """Remove arquivos PID e limpa processo."""
        if xapp_name == "tasam_actuator":
            self._stop_tasam_actuator_child()
        pid_path = XAPP_PID_PATHS.get(xapp_name)
        
        if pid_path and os.path.exists(pid_path):
            try:
                os.remove(pid_path)
            except:
                pass
        
        if xapp_name in self.processes:
            del self.processes[xapp_name]
    
    def cleanup_zombies(self):
        """Limpa TODOS os processos zumbis de xApps."""
        import subprocess
        print("[XAppManager] Limpando processos zumbis...")
        supervised_tasam = os.environ.get(
            "GREENRAN_TASAM_REQUIRE_E2_READY_BEFORE_RAPP", "0"
        ).strip().lower() in {"1", "true", "yes", "on"}

        if os.environ.get("GREENRAN_CLEAN_SCOPE", "instance") != "instance":
            patterns = [
                'xapp_slicer',
                'xapp_energy_sav',
                'xapp_vehicle_control.py',
                'run_slicer',
                'run_energy',
                'VehicleControl',
            ]
            if not supervised_tasam:
                patterns.append('xapp_tasam_actuator')
            for pattern in patterns:
                try:
                    subprocess.run(['pkill', '-9', '-f', pattern],
                                  capture_output=True, timeout=2)
                except Exception:
                    pass
        else:
            for xapp_name, pid_path in XAPP_PID_PATHS.items():
                if xapp_name == "tasam_actuator" and supervised_tasam:
                    continue
                if not os.path.exists(pid_path):
                    continue
                try:
                    with open(pid_path, 'r') as f:
                        pid = int(f.read().strip())
                    os.kill(pid, signal.SIGKILL)
                    print(f"[XAppManager] Processo {xapp_name} PID {pid} finalizado")
                except Exception:
                    pass

        if not supervised_tasam:
            self._stop_tasam_actuator_child()
        
        # Remover todos os PID files antigos
        for xapp_name, pid_path in XAPP_PID_PATHS.items():
            if xapp_name == "tasam_actuator" and supervised_tasam:
                continue
            if os.path.exists(pid_path):
                try:
                    os.remove(pid_path)
                    print(f"[XAppManager] PID file {pid_path} removido")
                except:
                    pass
        
        print("[XAppManager] Limpeza de zumbis concluída")
    
    def stop_all(self):
        """Para todos os xApps."""
        print("[XAppManager] Parando todos os xApps...")
        for xapp_name in list(XAPP_PATHS.keys()):
            self.stop(xapp_name)
    
    def get_status(self):
        """
        Retorna status de todos os xApps.
        
        Returns:
            dict: Status de cada xApp
        """
        status = {}
        for xapp_name in XAPP_PATHS.keys():
            status[xapp_name] = {
                'running': self.is_running(xapp_name),
                'pid': self.get_pid(xapp_name),
                'transport_mode': os.environ.get('GREENRAN_XAPP_MODE', 'socket'),
                'socket_required': os.environ.get('GREENRAN_XAPP_MODE', 'socket').strip().lower() in {'socket', 'integration', 'socket/integration'},
            }
        return status
    
    def wait_for_ready(self, xapp_name, timeout=10):
        """
        Espera xApp ficar pronto (conectar ao RIC).
        
        Args:
            xapp_name: 'slicer' ou 'energy_saver'
            timeout: Segundos máximo para esperar
        
        Returns:
            bool: True se ficou pronto a tempo
        """
        print(f"[XAppManager] Aguardando {xapp_name} ficar pronto...")
        
        log_path = XAPP_LOG_PATHS.get(xapp_name)
        start = time.time()
        
        while time.time() - start < timeout:
            if os.path.exists(log_path):
                try:
                    with open(log_path, 'r') as f:
                        content = f.read()
                        if 'Connected' in content or 'registered' in content.lower() or 'ready' in content.lower():
                            print(f"[XAppManager] {xapp_name} pronto!")
                            return True
                except:
                    pass
            
            if not self.is_running(xapp_name):
                print(f"[XAppManager] {xapp_name} morreu!")
                return False
            
            time.sleep(0.2)
        
        print(f"[XAppManager] Timeout esperando {xapp_name}")
        return False


if __name__ == '__main__':
    xm = XAppManager()
    
    print("\n=== XAppManager - Teste ===\n")
    
    print("Status inicial:")
    for name, info in xm.get_status().items():
        print(f"  {name}: {'RODANDO' if info['running'] else 'PARADO'} (PID: {info['pid']})")
    
    print("\nIniciando Slicer...")
    xm.start("slicer")
    
    print("\nStatus após iniciar Slicer:")
    for name, info in xm.get_status().items():
        print(f"  {name}: {'RODANDO' if info['running'] else 'PARADO'} (PID: {info['pid']})")
    
    print("\nParando Slicer...")
    xm.stop("slicer")
    
    print("\nStatus final:")
    for name, info in xm.get_status().items():
        print(f"  {name}: {'RODANDO' if info['running'] else 'PARADO'} (PID: {info['pid']})")
