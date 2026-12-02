//go:build windows

package node

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"golang.org/x/sys/windows"
)

// Needs an NTFS folder (exFAT has no ACLs): DICTATENET_ACL_TEST_DIR.
func TestPrepareStateDirIsPrivate(t *testing.T) {
	base := os.Getenv("DICTATENET_ACL_TEST_DIR")
	if base == "" {
		t.Skip("set DICTATENET_ACL_TEST_DIR to an NTFS folder")
	}
	dir := filepath.Join(base, "acl-test")
	defer os.RemoveAll(dir)
	if err := PrepareStateDir(dir); err != nil {
		t.Fatal(err)
	}
	sd, err := windows.GetNamedSecurityInfo(dir, windows.SE_FILE_OBJECT, windows.DACL_SECURITY_INFORMATION)
	if err != nil {
		t.Fatal(err)
	}
	s := sd.String()
	t.Logf("DACL: %s", s)
	if !strings.HasPrefix(s, "D:P") {
		t.Errorf("DACL not protected: %s", s)
	}
	if strings.Count(s, "(A;") != 2 || !strings.Contains(s, ";;;SY)") {
		t.Errorf("unexpected ACEs: %s", s)
	}
	// A file created inside inherits the private DACL.
	f := filepath.Join(dir, "tailscaled.state")
	os.WriteFile(f, []byte("{}"), 0o600)
	fsd, _ := windows.GetNamedSecurityInfo(f, windows.SE_FILE_OBJECT, windows.DACL_SECURITY_INFORMATION)
	if strings.Contains(fsd.String(), ";;;BU)") || strings.Contains(fsd.String(), ";;;BA)") {
		t.Errorf("file readable by Users/Administrators group: %s", fsd.String())
	}
	t.Logf("file DACL: %s", fsd.String())
}
