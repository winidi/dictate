//go:build windows

package node

import (
	"os"

	"golang.org/x/sys/windows"
)

// PrepareStateDir creates dir and gives it a protected DACL: full control
// for the current user and SYSTEM only, nothing inherited from the parent.
// (%LOCALAPPDATA% is private already; this guards against a data folder
// somewhere else.) File systems without ACLs (FAT/exFAT) cannot be
// restricted; that is reported as ErrNoACL and the caller may go on.
func PrepareStateDir(dir string) error {
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return err
	}
	tok := windows.GetCurrentProcessToken()
	user, err := tok.GetTokenUser()
	if err != nil {
		return err
	}
	sddl := "D:P(A;OICI;FA;;;" + user.User.Sid.String() + ")(A;OICI;FA;;;SY)"
	sd, err := windows.SecurityDescriptorFromString(sddl)
	if err != nil {
		return err
	}
	dacl, _, err := sd.DACL()
	if err != nil {
		return err
	}
	err = windows.SetNamedSecurityInfo(dir, windows.SE_FILE_OBJECT,
		windows.DACL_SECURITY_INFORMATION|windows.PROTECTED_DACL_SECURITY_INFORMATION, nil, nil, dacl, nil)
	if err != nil {
		return &NoACLError{Dir: dir, Err: err}
	}
	return nil
}
