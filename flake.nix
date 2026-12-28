{
  description = "MTG Stories - EPUB builder for Calibre from polarkac/MTG-Stories";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    flake-utils.url = "github:numtide/flake-utils";
  };

  outputs = { nixpkgs, flake-utils, ... }:
    flake-utils.lib.eachDefaultSystem (system:
      let
        pkgs = nixpkgs.legacyPackages.${system};
        python = pkgs.python3.withPackages (ps: with ps; [
          pytest
        ]);
      in
      {
        devShells.default = pkgs.mkShell {
          packages = with pkgs; [
            python
            git
            ffmpeg-headless
          ];

          PYTHONPATH = "src";

          shellHook = ''
            echo "mtg-stories: $(python3 --version), $(git --version)"
          '';
        };
      });
}
