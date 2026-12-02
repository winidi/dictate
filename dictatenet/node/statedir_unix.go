//go:build !windows

package node

import "os"

// PrepareStateDir creates dir and makes it private to this user (0700);
// tsnet writes its state file 0600 inside.
func PrepareStateDir(dir string) error {
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return err
	}
	return os.Chmod(dir, 0o700)
}
