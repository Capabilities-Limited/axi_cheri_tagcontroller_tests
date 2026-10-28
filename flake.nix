{
  description = "axi_tagctrl_top cocotb testbench: tools from nix, Python environment from uv";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
  # bender 0.32.1 in unstable fails its own tests; the stable channel has a working build.
  inputs.nixpkgsStable.url = "github:NixOS/nixpkgs/nixos-26.05";

  outputs = { self, nixpkgs, nixpkgsStable }:
    let
      system = "x86_64-linux";
      pkgs = import nixpkgs { inherit system; };
      stablePkgs = import nixpkgsStable { inherit system; };

      tools = (with pkgs; [ ccache gcc gnumake pkg-config python314 ruff uv verilator ]) ++ [ stablePkgs.bender ];
      env = {
        # uv uses the nix Python and never downloads its own, which would not run on nix.
        UV_PYTHON = "${pkgs.python314}/bin/python3";
        UV_PYTHON_DOWNLOADS = "never";
        # Wheels from PyPI (cocotb) need libstdc++ at run time.
        LD_LIBRARY_PATH = pkgs.lib.makeLibraryPath [ pkgs.stdenv.cc.cc.lib ];
      };

      # `nix run .#<name> -- <args>`: run `command` from the checkout the caller is in, with the
      # dev shell's tools and environment. The scripts write build/ next to themselves, so they
      # run from the checkout and not from the copy of the flake in the nix store. The caller's
      # directory is kept, so relative arguments mean what they say.
      app = name: description: extraTools: command: {
        type = "app";
        meta.description = description;
        program = pkgs.lib.getExe (pkgs.writeShellApplication {
          name = "tagctrl-${name}";
          runtimeInputs = tools ++ [ pkgs.git ] ++ extraTools;
          runtimeEnv = env;
          text = ''
            if ! root="$(git rev-parse --show-toplevel 2>/dev/null)" || [[ ! -f "$root/scripts/run.py" ]]; then
              echo "tagctrl-${name}: run this inside a checkout of axi_cheri_tagcontroller_tests" >&2
              exit 1
            fi
            ${command}
          '';
        });
      };
      uvPython = script: ''exec uv run --project "$root" python "$root/scripts/${script}" "$@"'';
    in {
      devShells.${system}.default = pkgs.mkShell ({ packages = tools; } // env);

      apps.${system} = rec {
        default = test;
        test = app "test" "Build the harness and run the tests (scripts/run.py)" [ ]
          (uvPython "run.py");
        ci = app "ci" "Clean, then run one CI leg (scripts/ci.sh)" [ ]
          ''exec "$root/scripts/ci.sh" "$@"'';
        clean = app "clean" "Remove build/" [ ]
          ''exec "$root/scripts/clean.sh" "$@"'';
        test-report = app "test-report" "Turn results.xml files into a Markdown summary" [ ]
          (uvPython "test-report.py");
        throughput-report = app "throughput-report" "Tabulate and compare throughput sweeps" [ ]
          (uvPython "throughput-report.py");
        diff-handshakes = app "diff-handshakes" "Compare the pin traces of two testbench revisions" [ ]
          (uvPython "diff_handshakes.py");
        diagrams = app "diagrams" "Render docs/resources/*.d2 to SVG" [ pkgs.d2 ] ''
          for src in "$root"/docs/resources/*.d2; do
            d2 "$src" "''${src%.d2}.svg"
          done
        '';
      };
    };
}
