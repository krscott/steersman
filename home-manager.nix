self:
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.services.steersman;
  inherit (lib) mkOption types;
  command = lib.escapeShellArgs (
    [
      (lib.getExe cfg.package)
      "--port"
      (toString cfg.port)
    ]
    ++ lib.optionals (cfg.externalOrigin != null) [
      "--external-origin"
      cfg.externalOrigin
    ]
    ++ lib.optionals (cfg.modelsDirectory != null) [
      "--models-dir"
      cfg.modelsDirectory
    ]
    ++ [
      "--"
      cfg.projectDirectory
    ]
  );
in
{
  options.services.steersman = {
    enable = lib.mkEnableOption "the Steersman gallery user service";
    package = mkOption {
      type = types.package;
      default = self.packages.${pkgs.stdenv.hostPlatform.system}.default;
      defaultText = lib.literalExpression "Steersman's default flake package";
      description = "Steersman package for the service and CLI.";
    };
    projectDirectory = mkOption {
      type = types.pathWith {
        absolute = true;
        inStore = false;
      };
      description = "Project directory to serve, created if missing.";
    };
    modelsDirectory = mkOption {
      type = types.nullOr (
        types.pathWith {
          absolute = true;
          inStore = false;
        }
      );
      default = null;
      description = "Authoritative local ComfyUI models directory for model verification.";
    };
    port = mkOption {
      type = types.ints.between 1 65535;
      default = 8189;
      description = "Loopback port for the gallery.";
    };
    externalOrigin = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "Exact public HTTPS origin served by a trusted proxy that preserves Host. By default only loopback is accepted.";
    };
  };

  config = lib.mkIf cfg.enable {
    home.packages = [ cfg.package ];
    systemd.user.services.steersman = {
      Unit = {
        Description = "Steersman gallery";
        # Restarting permanently empties Trash. Leave that decision to the user.
        X-SwitchMethod = "keep-old";
      };
      Install.WantedBy = [ "default.target" ];
      Service = {
        # Keep the running package and web assets reachable during Nix GC.
        WorkingDirectory = "${cfg.package}";
        ExecStart = toString (
          pkgs.writeShellScript "steersman-gallery" ''
            set -e
            ${pkgs.coreutils}/bin/mkdir -p -- ${lib.escapeShellArg cfg.projectDirectory}
            exec ${command}
          ''
        );
        TimeoutStopSec = "12min";
        Restart = "on-failure";
      };
    };
  };
}
